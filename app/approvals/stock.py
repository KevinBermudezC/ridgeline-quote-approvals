"""Stock sources for approval routing."""

import json
import logging
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

import httpx
from pydantic import ValidationError

from app.inventory import InventoryClient, StockReading, StockSnapshot

StockLookup = Callable[[list[str]], StockSnapshot]
logger = logging.getLogger(__name__)


def lookup_for_review(lookup: StockLookup, parts: list[str]) -> StockSnapshot:
    """An inventory failure leaves readings unverified. Never infer zero stock."""
    try:
        return lookup(parts) or {}
    except (httpx.HTTPError, OSError, ValueError, RuntimeError) as exc:
        # Keep this boundary limited to inventory. Pricing and routing errors
        # must still be reported normally.
        logger.warning(
            "Inventory lookup failed (%s), requesting specialist review",
            type(exc).__name__,
        )
        return {}


def fixture_lookup(path: Path) -> StockLookup:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise TypeError("Expected a stock snapshot keyed by part number")
    except (OSError, ValueError, TypeError) as exc:
        logger.warning("Inventory snapshot unavailable (%s)", type(exc).__name__)
        return lambda parts: {}

    readings: StockSnapshot = {}
    for part, item in raw.items():
        try:
            reading = StockReading.model_validate(item)
        except ValidationError:
            continue
        if reading.part_number == part:
            readings[part] = reading
    invalid = raw.keys() - readings.keys()

    def lookup(parts: list[str]) -> StockSnapshot:
        # Invalid entries remain unverified. Only absent parts are not_found.
        return {part: readings.get(part) for part in parts if part not in invalid}

    return lookup


def api_lookup(client: httpx.Client) -> StockLookup:
    return InventoryClient(client).lookup


@contextmanager
def stock_source(data_dir: Path, stock_api_url: str | None) -> Iterator[StockLookup]:
    if stock_api_url:
        with httpx.Client(base_url=stock_api_url) as client:
            yield api_lookup(client)
    else:
        yield fixture_lookup(data_dir / "stock_fixture.json")
