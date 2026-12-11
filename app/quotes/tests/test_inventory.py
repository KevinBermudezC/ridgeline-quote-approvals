"""Exercise the real HTTPX retry loop and the persisted sample workflow together."""

import json
import sqlite3
from contextlib import asynccontextmanager, closing

import httpx
import pytest

from app.database import DATA
from app.inventory import InventoryClient
from app.main import create_app

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend():
    return "asyncio"


@asynccontextmanager
async def processing_client(database, respond, waits):
    app = create_app(database)
    with httpx.Client(
        base_url="https://stock.test", transport=httpx.MockTransport(respond)
    ) as upstream:
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as client,
        ):
            app.state.approval_service.lookup = InventoryClient(
                upstream, sleep=waits.append
            ).lookup
            yield client


@pytest.mark.parametrize("recover", [True, False], ids=["recovered", "exhausted"])
async def test_one_retry_budget_for_all_samples_and_no_retry_on_reprocess(
    tmp_path, recover
):
    calls, waits = [], []
    drafts = json.loads((DATA / "draft_quotes.json").read_text())["drafts"]
    parts = list(
        dict.fromkeys(
            line["part_number"] for draft in drafts for line in draft["lines"]
        )
    )

    def respond(request):
        assert request.method == "GET"
        assert request.url.path == "/v1/stock"
        calls.append(request.url.params["part_numbers"].split(","))
        if len(calls) == 1:
            raise httpx.ConnectTimeout("connect timeout", request=request)
        if len(calls) == 2:
            return httpx.Response(503, json={"retry_after_seconds": 3})
        if not recover:
            raise httpx.ReadTimeout("read timeout", request=request)
        items = [
            {
                "part_number": part,
                "warehouses": {"DAL": 10},
                "as_of": "2026-10-12T14:00:00Z",
            }
            for part in parts
        ]
        return httpx.Response(200, json={"items": items, "not_found": []})

    async with processing_client(tmp_path / "quotes.sqlite3", respond, waits) as client:
        result = (
            (await client.post("/quotes/process-samples")).raise_for_status().json()
        )
        assert [row["draft_id"] for row in result] == [
            draft["draft_id"] for draft in drafts
        ]
        assert result[0]["net_total"] == "435.23"
        assert result[2]["approver_id"] == "U05"
        assert result[5]["approver_id"] == "U04"
        assert result[-1]["status"] == "duplicate"
        assert result[-1]["specialist_review_flags"] is None
        for row, draft in zip(result[:-1], drafts[:-1], strict=True):
            unavailable = [
                flag["line"]
                for flag in row["specialist_review_flags"]
                if flag["reason"] == "stock_unavailable"
            ]
            assert unavailable == (
                [] if recover else [line["line"] for line in draft["lines"]]
            )
            assert row["next_approver_id"] == draft["prepared_by"]
            if not recover:
                assert row["status"] == "specialist_review_required"
        first = (await client.get("/quotes/DQ-24101")).raise_for_status().json()
        if recover:
            assert first["inventory"]["RL104165"]["warehouses"] == {"DAL": 10}
            assert first["specialist_review_flags"] == []
            assert first["status"] == "pending_specialist_signoff"
        else:
            assert first["inventory"] == {}
        assert (await client.post("/quotes/process-samples")).json() == result
        events = (await client.get("/audit")).raise_for_status().json()
        assert [(e["draft_id"], e["action"], e["new_status"]) for e in events] == [
            (row["draft_id"], "process", row["status"]) for row in result
        ]
    assert calls == [parts] * 3
    assert waits == [1, 3]


@pytest.mark.parametrize(
    "exported_at,export_flags",
    [
        ("2026-10-11T02:30:00Z", []),
        (
            "2026-10-11T02:29:59.999999Z",
            [{"line": None, "reason": "stale_reporting_export"}],
        ),
    ],
)
async def test_saved_stock_distinguishes_fresh_stale_missing_and_unavailable(
    tmp_path, exported_at, export_flags
):
    # Official sample time is 2026-10-12 14:30 UTC. Exact thresholds are valid.
    database = tmp_path / "quotes.sqlite3"
    waits = []

    def respond(request):
        items = [
            {
                "part_number": "RL104165",
                "warehouses": {"DAL": 3},
                "as_of": "2026-10-11T14:30:00Z",
            },
            {
                "part_number": "RL134671",
                "warehouses": {"DAL": 2},
                "as_of": "2026-10-11T14:29:59.999999Z",
            },
            {
                "part_number": "RL142504",
                "warehouses": {"DAL": 0, "PHX": 0, "ATL": 0},
                "as_of": "2026-10-12T14:00:00Z",
            },
        ]
        return httpx.Response(200, json={"items": items, "not_found": ["RL159429"]})

    async with processing_client(database, respond, waits) as client:
        with closing(sqlite3.connect(database)) as db, db:
            db.execute("UPDATE export_metadata SET exported_at = ?", (exported_at,))
        (await client.post("/quotes/process-samples")).raise_for_status()
        first = (await client.get("/quotes/DQ-24101")).raise_for_status().json()
        second = (await client.get("/quotes/DQ-24102")).raise_for_status().json()
    assert waits == []
    assert first["status"] == "specialist_review_required"
    assert first["next_approver_id"] == "S01"
    assert first["specialist_review_flags"] == export_flags + [
        {"line": 2, "reason": "stale_stock"},
        {"line": 3, "reason": "stock_not_found"},
    ]
    assert first["inventory"]["RL159429"] is None
    assert first["inventory"]["RL134671"]["warehouses"] == {"DAL": 2}
    assert second["specialist_review_flags"] == export_flags + [
        {"line": 1, "reason": "out_of_stock"},
        {"line": 2, "reason": "stock_unavailable"},
        {"line": 3, "reason": "stock_unavailable"},
    ]
    assert set(second["inventory"]) == {"RL142504"}
    assert second["next_approver_id"] == "S02"
    assert second["approver_id"] == "U01"
