import json
from decimal import Decimal

import httpx
import pytest

from app.database import DATA
from app.main import create_app

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
async def client(tmp_path):
    app = create_app(tmp_path / "test.sqlite3")
    async with app.router.lifespan_context(app), httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as api:
        yield api


@pytest.mark.parametrize(
    "draft_id,list_total,base_total,net_total,discount",
    [
        ("DQ-24101", "473.08", "473.08", "435.23", "8.00"),
        ("DQ-24102", "161.54", "161.54", "132.46", "18.00"),
        ("DQ-24103", "987.82", "934.36", "728.80", "26.22"),
        ("DQ-24104", "3130.00", "3130.00", "2191.00", "30.00"),
        ("DQ-24105", "496.00", "496.00", "471.20", "5.00"),
        ("DQ-24106", "50160.00", "50160.00", "47652.00", "5.00"),
        ("DQ-24107", "539.50", "518.80", "456.54", "15.38"),
        ("DQ-24108", "1686.00", "1686.00", "1517.40", "10.00"),
        ("DQ-24109", "1727.00", "1678.40", "1409.86", "18.36"),
        ("DQ-24110", "161.54", "161.54", "132.46", "18.00"),
    ],
)
async def test_sample_pricing(client, draft_id, list_total, base_total, net_total, discount):
    response = await client.get(f"/drafts/{draft_id}/pricing")
    assert response.status_code == 200
    quote = response.json()
    assert quote["priced_at"] == "2026-10-12T09:30:00-05:00"
    assert quote["list_total"] == list_total
    assert quote["base_total"] == base_total
    assert quote["net_total"] == net_total
    assert round(Decimal(quote["effective_discount_pct"]), 2) == Decimal(discount)
    assert quote["flags"] == []
    flagged = {line["part_number"]: line["flags"] for line in quote["lines"] if line["flags"]}
    assert flagged == {
        "DQ-24105": {"RL195561": ["low_extraction_confidence"]},
        "DQ-24107": {"RL171482": ["expired_contract"]},
        "DQ-24109": {"RL172063": ["low_extraction_confidence"]},
    }.get(draft_id, {})


async def test_saved_and_submitted_drafts_return_the_same_preview(client):
    drafts = json.loads((DATA / "draft_quotes.json").read_text(encoding="utf-8"))["drafts"]
    draft = next(item for item in drafts if item["draft_id"] == "DQ-24107")
    saved = await client.get(f"/drafts/{draft['draft_id']}/pricing")
    submitted = await client.post("/pricing", json=draft)
    assert saved.status_code == submitted.status_code == 200
    assert saved.json() == submitted.json()


async def test_preview_uses_reporting_prices_and_validates_input(client):
    line = {
        "line": 1,
        "part_number": "RL171482",
        "quantity": 2,
        "unit": "EA",
        "extraction_confidence": "0.97",
        "unit_price": "0.01",
    }
    draft = {
        "draft_id": "preview",
        "customer_id": "C1001",
        "proposed_discount_pct": "12.5",
        "lines": [line],
    }
    response = await client.post("/pricing", json=draft)
    assert response.status_code == 200
    assert response.json()["lines"][0]["unit_price"] == "7.56"
    assert response.json()["net_total"] == "13.23"
    for change in [
        {"customer_id": "missing"},
        {"lines": []},
        {"lines": [line | {"quantity": 0}]},
        {"lines": [line | {"quantity": 10**30}]},
        {"lines": [line | {"unit": "BX"}]},
        {"lines": [line | {"part_number": "missing"}]},
        {"proposed_discount_pct": "101"},
    ]:
        assert (await client.post("/pricing", json=draft | change)).status_code == 422
    assert (await client.get("/drafts/unknown/pricing")).status_code == 404
