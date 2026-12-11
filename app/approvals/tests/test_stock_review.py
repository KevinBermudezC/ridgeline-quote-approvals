"""Exercise inventory failures through the actual pricing and routing endpoints."""

import json
import shutil
from contextlib import asynccontextmanager

import httpx
import pytest

from app.approvals.stock import fixture_lookup
from app.database import DATA
from app.inventory import InventoryClient
from app.main import create_app

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend():
    return "asyncio"


@asynccontextmanager
async def routing_client(tmp_path, lookup=None, data_dir=DATA):
    app = create_app(tmp_path / "test.sqlite3", data_dir=data_dir)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client,
    ):
        if lookup is not None:
            app.state.approval_service.lookup = lookup
        yield client


@pytest.mark.parametrize("failure", ["timeout", "503"])
async def test_exhausted_retries_keep_pricing_escalation_and_receipt(tmp_path, failure):
    calls, waits = [], []

    def fail(request):
        calls.append(request)
        if failure == "timeout":
            raise httpx.ReadTimeout("inventory unavailable", request=request)
        return httpx.Response(503, json={"retry_after_seconds": 2})

    draft = json.loads((DATA / "draft_quotes.json").read_text())["drafts"][1]
    draft.update(draft_id="new", rfq_id="RFQ-outage")
    with httpx.Client(
        transport=httpx.MockTransport(fail), base_url="http://stock"
    ) as upstream:
        inventory = InventoryClient(upstream, sleep=waits.append)
        async with routing_client(tmp_path, inventory.lookup) as client:
            response = await client.post("/approval-routing", json=draft)
            assert response.status_code == 200
            plan = response.json()
            assert plan["status"] == "specialist_review_required"
            assert (
                plan["next_approver_id"] == plan["specialist"]["approver_id"] == "S02"
            )
            assert plan["specialist_signoff_required"] is True
            assert plan["net_total"] == "132.46"
            assert plan["required_role"] == "regional_manager"
            assert plan["escalation"]["approver_id"] == "U01"
            assert plan["review_flags"] == [
                {
                    "code": "stock_unavailable",
                    "line": line["line"],
                    "part_number": line["part_number"],
                }
                for line in draft["lines"]
            ]
            retry = await client.post(
                "/approval-routing", json=draft | {"draft_id": "retry"}
            )
            assert retry.json()["duplicate_of"] == "new"
    assert len(calls) == 3
    assert waits == ([1, 2] if failure == "timeout" else [2, 4])


async def test_partial_stock_response_keeps_other_flags_and_good_readings(tmp_path):
    def respond(request):
        parts = request.url.params["part_numbers"].split(",")
        fixture = json.loads((DATA / "stock_fixture.json").read_text())
        # Keep fresh readings on lines 1, 2 and 7, and the stale one on 6.
        items = [fixture[parts[i]] for i in (0, 1, 5, 6)]
        items.append(fixture[parts[2]] | {"warehouses": {"DAL": 0, "PHX": 0, "ATL": 0}})
        return httpx.Response(200, json={"items": items, "not_found": [parts[3]]})

    with httpx.Client(
        transport=httpx.MockTransport(respond), base_url="http://stock"
    ) as upstream:
        async with routing_client(tmp_path, InventoryClient(upstream).lookup) as client:
            result = await client.get("/drafts/DQ-24109/approval-routing")
    assert result.status_code == 200
    plan = result.json()
    assert [(flag["line"], flag["code"]) for flag in plan["review_flags"]] == [
        (3, "low_extraction_confidence"),
        (3, "out_of_stock"),
        (4, "stock_not_found"),
        (5, "stock_unavailable"),
        (6, "stale_stock"),
    ]
    assert plan["next_approver_id"] == "S03"
    assert plan["escalation"]["approver_id"] == "U04"


async def test_lookup_exception_preserves_vp_requirement(tmp_path):
    def unavailable(parts):
        raise httpx.RequestError("lookup failed")

    async with routing_client(tmp_path, unavailable) as client:
        result = await client.get("/drafts/DQ-24104/approval-routing")
    assert result.status_code == 200
    plan = result.json()
    assert plan["required_role"] == "vp_sales"
    assert plan["next_approver_id"] == "S03"
    assert [flag["code"] for flag in plan["review_flags"]] == ["stock_unavailable"] * 2


@pytest.mark.parametrize("contents", [None, "invalid JSON", "[]"])
async def test_broken_stock_source_allows_startup_and_review(tmp_path, contents):
    shutil.copytree(DATA / "reporting_db", tmp_path / "reporting_db")
    shutil.copy(DATA / "draft_quotes.json", tmp_path)
    if contents is not None:
        (tmp_path / "stock_fixture.json").write_text(contents)
    async with routing_client(tmp_path, data_dir=tmp_path) as client:
        result = await client.get("/drafts/DQ-24101/approval-routing")
    assert result.status_code == 200
    plan = result.json()
    assert plan["net_total"] == "435.23"
    assert plan["status"] == "specialist_review_required"
    assert [flag["code"] for flag in plan["review_flags"]] == ["stock_unavailable"] * 3


async def test_bad_fixture_row_does_not_hide_valid_or_missing_parts(tmp_path):
    readings = json.loads((DATA / "stock_fixture.json").read_text())
    readings["RL134671"]["as_of"] = "invalid"
    del readings["RL159429"]
    path = tmp_path / "stock_fixture.json"
    path.write_text(json.dumps(readings))
    async with routing_client(tmp_path, fixture_lookup(path)) as client:
        result = await client.get("/drafts/DQ-24101/approval-routing")
    assert result.status_code == 200
    assert result.json()["review_flags"] == [
        {"line": 2, "part_number": "RL134671", "code": "stock_unavailable"},
        {"line": 3, "part_number": "RL159429", "code": "stock_not_found"},
    ]
