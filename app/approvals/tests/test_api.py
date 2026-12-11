import json
import sqlite3
from contextlib import closing
from decimal import Decimal

import httpx
import pytest

from app.approvals.models.policy import POLICY_FILE
from app.database import DATA
from app.main import create_app

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
def database(tmp_path):
    return tmp_path / "test.sqlite3"


@pytest.fixture
async def client(database, tmp_path, request):
    config = json.loads(POLICY_FILE.read_text())
    config.update(getattr(request, "param", {}))
    policy_path = tmp_path / "policy.json"
    policy_path.write_text(json.dumps(config))
    app = create_app(database, policy_path=policy_path)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as api,
    ):
        yield api


@pytest.mark.parametrize(
    "number,role,escalation,next_person,flags",
    [
        (1, "quote_specialist", None, "S01", []),
        (2, "regional_manager", "U01", "S02", []),
        (3, "vp_sales", "U05", "S01", [(3, "stock_not_found")]),
        (4, "vp_sales", "U05", "S03", [(1, "stale_stock")]),
        (5, "quote_specialist", None, "S02", [(3, "low_extraction_confidence")]),
        (6, "regional_manager", "U04", "S03", []),
        (7, "regional_manager", "U01", "S01", [(1, "expired_contract")]),
        (8, "quote_specialist", None, "S02", [(1, "out_of_stock")]),
        (
            9,
            "regional_manager",
            "U04",
            "S03",
            [(3, "low_extraction_confidence"), (6, "stale_stock")],
        ),
    ],
)
async def test_sample_routes(client, number, role, escalation, next_person, flags):
    response = await client.get(f"/drafts/DQ-2410{number}/approval-routing")
    assert response.status_code == 200
    plan = response.json()
    assert plan["evaluated_at"] == "2026-10-12T09:30:00-05:00"
    assert plan["specialist_signoff_required"] is True
    assert plan["required_role"] == role
    assert plan["next_approver_id"] == next_person
    assert [(flag["line"], flag["code"]) for flag in plan["review_flags"]] == flags
    assert (plan["escalation"] or {}).get("approver_id") == escalation
    if escalation == "U04":
        assert plan["escalation"]["primary_approver_id"] == "U02"
        assert plan["escalation"]["backup_chain"] == ["U04"]
    if flags or escalation:
        assert plan["status"] == "specialist_review_required"
        assert plan["specialist"]["approver_id"] == next_person
    else:
        assert plan["status"] == "pending_specialist_signoff"


async def test_duplicate_and_missing_sample(client):
    response = await client.get("/drafts/DQ-24110/approval-routing")
    assert response.json() == {
        "draft_id": "DQ-24110",
        "status": "duplicate",
        "duplicate_of": "DQ-24102",
        "next_approver_id": None,
    }
    assert (await client.get("/drafts/missing/approval-routing")).status_code == 404


async def test_reprice_post_and_route_to_east_manager(client):
    draft = json.loads((DATA / "draft_quotes.json").read_text())["drafts"][0]
    draft.update(
        customer_id="C1006",
        proposed_discount_pct="16",
        effective_discount_pct="50",
        net_total="0",
        required_role="quote_specialist",
    )
    response = await client.post("/approval-routing", json=draft)
    plan = response.json()
    assert plan["customer_region"] == "East"
    assert plan["next_approver_id"] == "S01"
    assert plan["escalation"]["approver_id"] == "U03"
    assert plan["reasons"] == ["manager_discount"]
    draft["prepared_by"] = "U03"
    assert (await client.post("/approval-routing", json=draft)).status_code == 409
    draft["customer_id"] = "unknown"
    assert (await client.post("/approval-routing", json=draft)).status_code == 422


@pytest.mark.parametrize(
    "client",
    [
        {
            "manager_discount_above_pct": "4",
            "vp_discount_above_pct": "7.99",
            "pricing_review": {
                "min_extraction_confidence": "0.98",
                "max_export_age_hours": 30,
            },
            "max_stock_age_hours": 1,
            "duplicate_window_hours": 1,
        }
    ],
    indirect=True,
)
async def test_custom_json_controls_routing_and_pricing_flags(client):
    plan = (await client.get("/drafts/DQ-24101/approval-routing")).json()
    assert plan["required_role"] == "vp_sales"
    assert plan["next_approver_id"] == "S01"
    assert {flag["code"] for flag in plan["review_flags"]} == {
        "low_extraction_confidence",
        "stale_stock",
        "stale_reporting_export",
    }
    quote = (await client.get("/drafts/DQ-24101/pricing")).json()
    assert quote["flags"] == ["stale_reporting_export"]
    assert quote["lines"][0]["flags"] == ["low_extraction_confidence"]
    formerly_duplicate = (await client.get("/drafts/DQ-24110/approval-routing")).json()
    assert formerly_duplicate["required_role"] == "vp_sales"


@pytest.mark.parametrize(
    "client", [{"manager_net_at_least": "435.2336"}], indirect=True
)
async def test_custom_threshold_uses_unrounded_amount(client):
    plan = (await client.get("/drafts/DQ-24101/approval-routing")).json()
    assert plan["net_total"] == "435.23"
    assert plan["unrounded_net_total"] == "435.2336"
    assert plan["reasons"] == ["high_net_total"]
    assert plan["next_approver_id"] == "S01"
    assert plan["escalation"]["approver_id"] == "U01"


@pytest.mark.parametrize(
    "contract,discount,quantity,net,role,approver",
    [
        ("85.00", "0", 1, "85.00", "quote_specialist", "S01"),
        ("85.00", "0.001", 1, "84.99915", "regional_manager", "U01"),
        ("75.00", "0", 1, "75.00", "regional_manager", "U01"),
        ("75.00", "0.001", 1, "74.99925", "vp_sales", "U05"),
        (None, "0.00001", 250, "24999.9975", "quote_specialist", "S01"),
        (None, "0", 250, "25000.00", "regional_manager", "U01"),
        (None, "30", 400, "28000.00", "vp_sales", "U05"),
    ],
)
async def test_routing_from_exact_line_prices(
    client, database, contract, discount, quantity, net, role, approver
):
    # A $100 list price makes the contract discount exact at both cutoffs.
    with closing(sqlite3.connect(database)) as db, db:
        db.execute(
            "UPDATE products SET list_price='100.00' WHERE part_number='RL104165'"
        )
        if contract:
            db.execute(
                """INSERT INTO contract_prices VALUES
                   ('C1002', 'RL104165', ?, '2026-01-01', '2026-12-31')""",
                (contract,),
            )
    draft = json.loads((DATA / "draft_quotes.json").read_text())["drafts"][0]
    draft["rfq_id"] = "RFQ-boundary"
    draft["proposed_discount_pct"] = discount
    draft["lines"] = [draft["lines"][0] | {"quantity": quantity}]
    response = await client.post("/approval-routing", json=draft)
    assert response.status_code == 200
    plan = response.json()
    assert Decimal(plan["unrounded_net_total"]) == Decimal(net)
    assert Decimal(plan["effective_discount_pct"]) == 100 - Decimal(net) / quantity
    assert plan["required_role"] == role
    assert plan["next_approver_id"] == "S01"
    assert (plan["escalation"] or plan["specialist"])["approver_id"] == approver
    assert plan["specialist_signoff_required"] is True
    assert plan["review_flags"] == []


@pytest.mark.parametrize(
    "draft_id,absent,assignment,primary,backups",
    [
        ("DQ-24101", "S01", "specialist", "S01", ["S02"]),
        ("DQ-24106", "U04", "escalation", "U02", ["U04", "U05"]),
    ],
)
async def test_delegation_on_a_one_day_absence(
    client, database, draft_id, absent, assignment, primary, backups
):
    with closing(sqlite3.connect(database)) as db, db:
        db.execute(
            """UPDATE approvers SET out_of_office_from='2026-10-12',
               out_of_office_to='2026-10-12' WHERE approver_id=?""",
            (absent,),
        )
    response = await client.get(f"/drafts/{draft_id}/approval-routing")
    assert response.status_code == 200
    plan = response.json()
    assert plan[assignment]["primary_approver_id"] == primary
    assert plan[assignment]["backup_chain"] == backups
    assert plan[assignment]["approver_id"] == backups[-1]
    assert plan["next_approver_id"] == plan["specialist"]["approver_id"]


async def test_unavailable_vp_without_backup_blocks_routing(client, database):
    with closing(sqlite3.connect(database)) as db, db:
        db.execute(
            """UPDATE approvers SET out_of_office_from='2026-10-10',
               out_of_office_to='2026-10-12' WHERE approver_id='U05'"""
        )
    response = await client.get("/drafts/DQ-24103/approval-routing")
    assert response.status_code == 409
    assert "No available backup for U05" in response.json()["detail"]
