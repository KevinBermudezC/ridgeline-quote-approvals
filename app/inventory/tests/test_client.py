import httpx
import pytest

from app.inventory import InventoryClient


def test_stock_batches_distinguish_not_found_from_outage():
    parts = [f"P{i}" for i in range(51)]

    def respond(request):
        batch = request.url.params["part_numbers"].split(",")
        assert len(batch) <= 50
        if batch == ["P50"]:
            return httpx.Response(503)
        return httpx.Response(
            200,
            json={
                "items": [reading("P0")],
                "not_found": batch[1:],
            },
        )

    with httpx.Client(
        transport=httpx.MockTransport(respond), base_url="http://test"
    ) as client:
        delays = []
        stock = InventoryClient(client, sleep=delays.append).lookup(parts)
    assert delays == [1, 2]
    assert stock["P0"].warehouses == reading("P0")["warehouses"]
    assert stock["P1"] is None
    assert "P50" not in stock


def reading(part):
    return {
        "part_number": part,
        "warehouses": {"DAL": 0, "PHX": 4, "ATL": 5},
        "as_of": "2026-10-12T08:00:00-05:00",
    }


def test_deduplicates_and_batches_in_input_order_with_per_attempt_timeouts():
    requests = []

    def respond(request):
        assert request.method == "GET"
        assert request.url.path == "/v1/stock"
        assert request.extensions["timeout"] == {
            "connect": 2.0,
            "read": 5.0,
            "write": 5.0,
            "pool": 5.0,
        }
        batch = request.url.params["part_numbers"].split(",")
        requests.append(batch)
        return httpx.Response(
            200, json={"items": [reading(part) for part in batch], "not_found": []}
        )

    parts = [f"P{i}" for i in range(101)]
    with httpx.Client(
        transport=httpx.MockTransport(respond), base_url="http://test"
    ) as client:
        inventory = InventoryClient(client)
        assert inventory.lookup([]) == {}
        stock = inventory.lookup(parts + parts)
    assert requests == [parts[:50], parts[50:100], parts[100:]]
    assert set(stock) == set(parts)
    assert stock["P1"].warehouses["PHX"] == 4
    assert stock["P1"].as_of.isoformat() == "2026-10-12T08:00:00-05:00"


def test_503_backoff_respects_hint_and_succeeds_on_third_attempt():
    calls, delays = [], []

    def respond(request):
        calls.append(request.url)
        if len(calls) < 3:
            return httpx.Response(
                503, json={"error": "service_unavailable", "retry_after_seconds": 2}
            )
        return httpx.Response(200, json={"items": [reading("A")], "not_found": ["B"]})

    with httpx.Client(
        transport=httpx.MockTransport(respond), base_url="http://test"
    ) as client:
        stock = InventoryClient(client, sleep=delays.append).lookup(["A", "B"])
    assert len(calls) == 3
    assert len(set(calls)) == 1
    assert delays == [2, 4]
    assert stock["A"].part_number == "A"
    assert stock["B"] is None


@pytest.mark.parametrize(
    "error", [httpx.ConnectTimeout, httpx.ReadTimeout, httpx.ConnectError]
)
def test_transport_failures_exhaust_three_attempts_without_a_final_sleep(error):
    calls, delays = [], []

    def respond(request):
        calls.append(request)
        raise error("temporary failure", request=request)

    with httpx.Client(
        transport=httpx.MockTransport(respond), base_url="http://test"
    ) as client:
        stock = InventoryClient(client, sleep=delays.append).lookup(["A"])
    assert stock == {}
    assert len(calls) == 3
    assert delays == [1, 2]


def test_attempt_budget_and_backoff_restart_for_each_batch():
    batches, delays = [], []

    def respond(request):
        batch = request.url.params["part_numbers"].split(",")
        batches.append(batch)
        if len(batches) in (1, 4):
            raise httpx.ReadTimeout("timeout", request=request)
        if len(batches) in (2, 3):
            return httpx.Response(502, text="bad gateway")
        return httpx.Response(200, json={"items": [reading("P50")], "not_found": []})

    parts = [f"P{i}" for i in range(51)]
    with httpx.Client(
        transport=httpx.MockTransport(respond), base_url="http://test"
    ) as client:
        stock = InventoryClient(client, sleep=delays.append).lookup(parts)
    assert batches == [parts[:50]] * 3 + [parts[50:]] * 2
    assert delays == [1, 2, 1]
    assert list(stock) == ["P50"]


@pytest.mark.parametrize("status", [400, 401, 404])
def test_permanent_errors_are_not_retried_or_treated_as_missing_parts(status):
    calls, delays = [], []

    def respond(request):
        calls.append(request)
        return httpx.Response(status, json={"error": "bad_request"})

    with httpx.Client(
        transport=httpx.MockTransport(respond), base_url="http://test"
    ) as client:
        stock = InventoryClient(client, sleep=delays.append).lookup(["A"])
    assert stock == {}
    assert len(calls) == 1
    assert delays == []


def test_partial_response_preserves_only_verified_requested_parts():
    def respond(request):
        return httpx.Response(
            200,
            json={
                "items": [reading("A"), {"part_number": "B"}, reading("unexpected")],
                "not_found": ["C", "other"],
            },
        )

    with httpx.Client(
        transport=httpx.MockTransport(respond), base_url="http://test"
    ) as client:
        stock = InventoryClient(client).lookup(["A", "B", "C", "D"])
    assert set(stock) == {"A", "C"}
    assert stock["A"].part_number == "A"
    assert stock["C"] is None


@pytest.mark.parametrize(
    "payload,verified",
    [
        ({"items": [reading("A")], "not_found": None}, {"A"}),
        ({"items": None, "not_found": ["B"]}, {"B"}),
        ({"items": [reading("A"), reading("B")], "not_found": ["B"]}, {"A"}),
        (
            {
                "items": [reading("A"), reading("A") | {"warehouses": {"DAL": 0}}],
                "not_found": [],
            },
            set(),
        ),
    ],
)
def test_invalid_or_conflicting_results_leave_only_verified_parts(payload, verified):
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json=payload))
    with httpx.Client(transport=transport, base_url="http://test") as client:
        assert set(InventoryClient(client).lookup(["A", "B"])) == verified


@pytest.mark.parametrize("status", [408, 429, 500, 502, 503, 504])
def test_transient_http_status_retries_same_batch_and_stops_on_success(status):
    calls, waits = [], []

    def respond(request):
        calls.append(request.url.params["part_numbers"])
        if len(calls) == 1:
            return httpx.Response(status)
        return httpx.Response(200, json={"items": [reading("A")], "not_found": ["B"]})

    with httpx.Client(
        transport=httpx.MockTransport(respond), base_url="https://stock.test"
    ) as client:
        result = InventoryClient(client, sleep=waits.append).lookup(["A", "B", "A"])
    assert calls == ["A,B", "A,B"]
    assert waits == [1]
    assert result["A"].warehouses == reading("A")["warehouses"]
    assert result["B"] is None
