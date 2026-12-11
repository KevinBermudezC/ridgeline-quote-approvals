import asyncio
import sqlite3
from contextlib import asynccontextmanager, closing

import httpx
import pytest

from app.main import create_app
from app.process.service import run_batch

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend():
    return "asyncio"


@asynccontextmanager
async def client_for(path):
    app = create_app(path)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client,
    ):
        yield client


@pytest.fixture
async def client(tmp_path):
    async with client_for(tmp_path / "quotes.sqlite3") as api:
        response = await api.post("/quotes/process-samples")
        assert response.status_code == 200
        yield api


async def test_process_matches_batch_and_saves_readings(tmp_path):
    batch = run_batch(output=tmp_path / "batch.json")
    async with client_for(tmp_path / "quotes.sqlite3") as client:
        assert (await client.get("/quotes")).json() == []
        first = (await client.post("/quotes/process-samples")).json()
        assert len(first) == len(batch) == 10
        assert (await client.get("/quotes")).json() == first
        for actual, expected in zip(first, batch, strict=True):
            for field in expected.keys() - {"status"}:
                assert actual[field] == expected[field]
        assert first[-1]["status"] == "duplicate"
        assert first[-1]["next_approver_id"] is None
        details = (await client.get("/quotes/DQ-24107")).json()
        assert details["draft"]["prepared_by"] == "S01"
        assert details["pricing"]["lines"][2]["price_source"] == "contract"
        assert details["inventory"]["RL159429"]["warehouses"]["DAL"] == 67
        assert details["initial_routing"]["required_role"] == "regional_manager"
        assert details["decisions"] == []
        missing = (await client.get("/quotes/DQ-24103")).json()
        assert missing["inventory"]["RL120374"] is None


async def test_restart_and_reprocess_keep_decisions(tmp_path):
    path = tmp_path / "quotes.sqlite3"
    async with client_for(path) as client:
        await client.post("/quotes/process-samples")
        approved = (
            await client.post("/quotes/DQ-24101/approve", headers={"X-User-Id": "S01"})
        ).json()
        reviewed = await client.post(
            "/quotes/DQ-24102/approve", headers={"X-User-Id": "S02"}
        )
        assert reviewed.json()["next_approver_id"] == "U01"
        rejected = (
            await client.post(
                "/quotes/DQ-24102/reject",
                headers={"X-User-Id": "U01"},
                json={"reason": "Discount not authorized"},
            )
        ).json()
        assert approved["status"] == "approved"
        assert rejected["status"] == "rejected"
        assert rejected["decisions"][-1]["reason"] == "Discount not authorized"
        assert rejected["decisions"][-1]["from_status"] == "pending_approval"
        assert rejected["decisions"][-1]["actor_id"] == "U01"
        assert rejected["decisions"][-1]["action"] == "reject"

    async with client_for(path) as client:
        rows = (await client.post("/quotes/process-samples")).json()
        assert len(rows) == 10
        for previous in [approved, rejected]:
            url = f"/quotes/{previous['draft_id']}"
            assert (await client.get(url)).json() == previous
            for action in ["approve", "reject"]:
                response = await client.post(
                    f"{url}/{action}", headers={"X-User-Id": "S01"}
                )
                assert response.status_code == 409
            assert (await client.get(url)).json() == previous


@pytest.mark.parametrize(
    "draft_id,specialist,approver",
    [
        ("DQ-24102", "S02", "U01"),
        ("DQ-24103", "S01", "U05"),
        ("DQ-24106", "S03", "U04"),
        ("DQ-24109", "S03", "U04"),
    ],
)
async def test_specialist_review_then_escalation_and_final_signoff(
    client, draft_id, specialist, approver
):
    url = f"/quotes/{draft_id}/approve"
    assert (await client.post(url, headers={"X-User-Id": approver})).status_code == 403
    review = (
        await client.post(
            url, headers={"X-User-Id": specialist}, json={"reason": "Verified lines"}
        )
    ).json()
    assert review["status"] == "pending_approval"
    assert review["next_approver_id"] == approver
    assert (
        await client.post(url, headers={"X-User-Id": specialist})
    ).status_code == 403
    escalation = (await client.post(url, headers={"X-User-Id": approver})).json()
    assert escalation["status"] == "pending_specialist_signoff"
    assert escalation["next_approver_id"] == specialist
    assert (await client.post(url, headers={"X-User-Id": approver})).status_code == 403
    final = (await client.post(url, headers={"X-User-Id": specialist})).json()
    assert final["status"] == "approved"
    assert final["next_approver_id"] is None
    assert [event["actor_id"] for event in final["decisions"]] == [
        specialist,
        approver,
        specialist,
    ]
    assert [event["to_status"] for event in final["decisions"]] == [
        "pending_approval",
        "pending_specialist_signoff",
        "approved",
    ]
    assert final["initial_routing"] == review["initial_routing"]


@pytest.mark.parametrize("action", ["approve", "reject"])
async def test_ineligible_requests_leave_no_decision(client, action):
    assert (await client.get("/quotes/unknown")).status_code == 404
    for draft, actor, expected in [
        ("unknown", "S02", 404),
        ("DQ-24110", "S02", 409),
        ("DQ-24106", "U02", 403),
        ("DQ-24106", " ", 401),
        ("DQ-24106", "unknown", 403),
        ("DQ-24106", "S01", 403),
        ("DQ-24106", "U04", 403),
    ]:
        response = await client.post(
            f"/quotes/{draft}/{action}", headers={"X-User-Id": actor}
        )
        assert response.status_code == expected
    for draft in ["DQ-24110", "DQ-24106"]:
        assert (await client.get(f"/quotes/{draft}")).json()["decisions"] == []


async def test_concurrent_decisions_have_one_winner(client):
    url = "/quotes/DQ-24101"
    responses = await asyncio.gather(
        *(
            client.post(f"{url}/{action}", headers={"X-User-Id": "S01"})
            for action in ["approve", "reject"]
        )
    )
    assert sorted(r.status_code for r in responses) == [200, 409]
    detail = (await client.get(url)).json()
    assert len(detail["decisions"]) == 1
    assert detail["status"] == detail["decisions"][0]["to_status"]


async def test_failed_update_rolls_back_decision(tmp_path):
    path = tmp_path / "quotes.sqlite3"
    async with client_for(path) as client:
        await client.post("/quotes/process-samples")
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("""CREATE TRIGGER fail_update BEFORE UPDATE ON quotes
                          BEGIN SELECT RAISE(ABORT, 'failed write'); END""")
        with pytest.raises(sqlite3.IntegrityError, match="failed write"):
            await client.post("/quotes/DQ-24101/approve", headers={"X-User-Id": "S01"})
        details = (await client.get("/quotes/DQ-24101")).json()
        assert details["status"] == "pending_specialist_signoff"
        assert details["decisions"] == []


@pytest.mark.parametrize("action", ["approve", "reject"])
async def test_identity_comes_only_from_one_header(client, action):
    url = f"/quotes/DQ-24101/{action}"
    assert (await client.post(url)).status_code == 401
    body = {"actor_id": "S01"}
    assert (await client.post(url, json=body)).status_code == 401
    spoof = await client.post(url, headers={"X-User-Id": "S02"}, json=body)
    assert spoof.status_code == 422
    repeated = await client.post(
        url, headers=[("X-User-Id", "S01"), ("x-user-id", "S02")]
    )
    assert repeated.status_code == 400
    assert (await client.get("/quotes/DQ-24101")).json()["decisions"] == []
    ok = await client.post(url, headers={"X-user-id": "S01"})
    assert ok.status_code == 200
    assert ok.json()["decisions"][0]["actor_id"] == "S01"


@pytest.mark.parametrize("action", ["approve", "reject"])
async def test_backup_is_the_only_eligible_escalation(client, action):
    url = "/quotes/DQ-24106"
    first = await client.post(f"{url}/approve", headers={"X-User-Id": "S03"})
    assert first.json()["next_approver_id"] == "U04"
    for actor in ["U01", "U02", "U03", "U05", "S03"]:
        denied = await client.post(f"{url}/{action}", headers={"X-User-Id": actor})
        assert denied.status_code == 403
    assert (await client.get(url)).json() == first.json()
    ok = await client.post(f"{url}/{action}", headers={"X-User-Id": "U04"})
    assert ok.status_code == 200
    assert ok.json()["decisions"][-1]["actor_id"] == "U04"


@pytest.mark.parametrize(
    "change",
    [
        "DELETE FROM approvers WHERE approver_id = 'S01'",
        "UPDATE approvers SET role = 'regional_manager' WHERE approver_id = 'S01'",
        "UPDATE approvers SET out_of_office_from = '2026-10-12' WHERE approver_id = 'S01'",
    ],
)
async def test_directory_rechecked_before_decision(client, tmp_path, change):
    with closing(sqlite3.connect(tmp_path / "quotes.sqlite3")) as db, db:
        db.execute(change)
    response = await client.post(
        "/quotes/DQ-24101/approve", headers={"X-User-Id": "S01"}
    )
    assert response.status_code == 403
    assert (await client.get("/quotes/DQ-24101")).json()["decisions"] == []


async def test_specialist_backup_must_be_assigned(tmp_path):
    path = tmp_path / "quotes.sqlite3"
    async with client_for(path) as client:
        with closing(sqlite3.connect(path)) as db, db:
            db.execute(
                "UPDATE approvers SET out_of_office_from='2026-10-12' WHERE approver_id='S01'"
            )
        await client.post("/quotes/process-samples")
        url = "/quotes/DQ-24101/approve"
        assert (await client.post(url, headers={"X-User-Id": "S01"})).status_code == 403
        ok = await client.post(url, headers={"X-User-Id": "S02"})
        assert ok.json()["status"] == "approved"


async def test_legacy_pending_quotes_require_review_and_restart_preserves_it(tmp_path):
    path = tmp_path / "quotes.sqlite3"
    url = "/quotes/DQ-24102"
    async with client_for(path) as client:
        await client.post("/quotes/process-samples")
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("""UPDATE quotes SET status='pending_approval', next_approver_id='U01'
                          WHERE draft_id='DQ-24102'""")
        bypass = await client.post(f"{url}/approve", headers={"X-User-Id": "U01"})
        assert bypass.status_code == 409
    async with client_for(path) as client:
        migrated = (await client.get(url)).json()
        assert migrated["next_approver_id"] == "S02"
        assert migrated["status"] == "specialist_review_required"
        assert not migrated["decisions"]
        reviewed = await client.post(f"{url}/approve", headers={"X-User-Id": "S02"})
        assert reviewed.json()["next_approver_id"] == "U01"
    async with client_for(path) as client:
        assert (await client.get(url)).json() == reviewed.json()


async def test_simultaneous_approvals_cannot_skip_review_or_escalation(client):
    url = "/quotes/DQ-24102"
    for actor, expected, count in [
        ("S02", [200, 403], 1),
        ("U01", [200, 403], 2),
        ("S02", [200, 409], 3),
    ]:
        responses = await asyncio.gather(
            *(
                client.post(f"{url}/approve", headers={"X-User-Id": actor})
                for _ in range(2)
            )
        )
        assert sorted(response.status_code for response in responses) == expected
        assert len((await client.get(url)).json()["decisions"]) == count
