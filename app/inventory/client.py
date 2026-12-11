"""Batched, read-only access to Ridgeline inventory."""

import time
from collections.abc import Callable, Iterable
from itertools import batched

import httpx
from pydantic import ValidationError

from .models import StockReading, StockSnapshot

BATCH_SIZE = 50
MAX_ATTEMPTS = 3
TIMEOUT = httpx.Timeout(5.0, connect=2.0)
RETRYABLE_STATUSES = {408, 429, 500, 502, 503, 504}
MAX_DELAY_SECONDS = 30.0


def _retry_hint(response: httpx.Response) -> float:
    try:
        body = response.json()
    except ValueError:
        return 0.0
    seconds = body.get("retry_after_seconds") if isinstance(body, dict) else None
    if type(seconds) in (int, float) and seconds > 0:
        return min(seconds, MAX_DELAY_SECONDS)
    return 0.0


def _parse_batch(response: httpx.Response, parts: tuple[str, ...]) -> StockSnapshot:
    try:
        data = response.json()
    except ValueError:
        return {}
    if not isinstance(data, dict):
        return {}
    items, missing = data.get("items"), data.get("not_found")
    # A defective section must not discard the other section's valid results.
    result: StockSnapshot = {}
    if isinstance(missing, list):
        result = {part: None for part in parts if part in missing}
    if not isinstance(items, list):
        return result
    conflicts = set()
    for item in items:
        try:
            reading = StockReading.model_validate(item)
        except ValidationError:
            continue
        part = reading.part_number
        if part not in parts or part in conflicts:
            continue
        if part in result and result[part] != reading:
            # Contradictory readings require confirmation by a specialist.
            conflicts.add(part)
            del result[part]
        else:
            result[part] = reading
    return result


class InventoryClient:
    """Use a shared HTTPX client owned and closed by the application."""

    def __init__(
        self,
        client: httpx.Client,
        *,
        timeout: httpx.Timeout = TIMEOUT,
        sleep: Callable[[float], None] = time.sleep,
    ):
        self.client = client
        self.timeout = timeout
        self.sleep = sleep

    def lookup(self, parts: Iterable[str]) -> StockSnapshot:
        result: StockSnapshot = {}
        for batch in batched(dict.fromkeys(parts), BATCH_SIZE):
            result.update(self._request_batch(batch))
        return result

    def _request_batch(self, parts: tuple[str, ...]) -> StockSnapshot:
        params = {"part_numbers": ",".join(parts)}
        delay = 1.0
        for attempt in range(1, MAX_ATTEMPTS + 1):
            try:
                response = self.client.get(
                    "/v1/stock", params=params, timeout=self.timeout
                )
            except (httpx.TransportError, httpx.DecodingError):
                # Connection failures and timeouts share the same retry budget.
                pass
            except httpx.HTTPError:
                # An unrecoverable HTTP failure affects only this batch.
                return {}
            else:
                if response.status_code == 200:
                    return _parse_batch(response, parts)
                if response.status_code not in RETRYABLE_STATUSES:
                    return {}
                delay = max(delay, _retry_hint(response))

            if attempt < MAX_ATTEMPTS:
                self.sleep(delay)
                delay = min(delay * 2, MAX_DELAY_SECONDS)
        return {}
