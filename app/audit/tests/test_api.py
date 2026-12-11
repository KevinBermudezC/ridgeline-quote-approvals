import asyncio
import json
import sqlite3
from contextlib import asynccontextmanager, closing
from datetime import datetime, timedelta

import httpx
import pytest

from app.database import DATA
from app.main import create_app

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend():
    return "asyncio"


@asynccontextmanager
async def client_for(database):
    app = create_app(database)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client,
    ):
        yield client


@pytest.fixture
def database(tmp_path):
    return tmp_path / "audit.sqlite3"


@pytest.fixture
def draft():
    sample = json.loads((DATA / "draft_quotes.json").read_text())["drafts"][0]
    return sample | {"draft_id": "submitted", "rfq_id": "audit-test"}


async def test_sample_events_are_ordered_and_idempotent(database):
    async with client_for(database) as client:
        assert (await client.get("/audit")).json() == []
        response = await client.post(
            "/quotes/process-samples", headers={"X-User-Id": "S03"}
        )
        events = (await client.get("/audit")).json()
        assert len(events) == 10
        for event, quote in zip(events, response.json(), strict=True):
            assert event["draft_id"] == quote["draft_id"]
            assert event["action"] == "process"
            assert event["actor_id"] == "S03"
            assert event["timestamp"] == quote["processed_at"]
            assert datetime.fromisoformat(event["timestamp"]).utcoffset() == timedelta(
                0
            )
            assert event["previous_status"] is event["previous_approver_id"] is None
            assert event["new_status"] == quote["status"]
            assert event["new_approver_id"] == quote["next_approver_id"]
        assert events[-1]["new_status"] == "duplicate"
        await client.post("/quotes/process-samples")
        assert (await client.get("/audit")).json() == events
        assert (await client.get("/audit?draft_id=unknown")).json() == []
        assert (await client.get("/quotes/unknown/audit")).status_code == 404


async def test_history_tracks_each_step_and_survives_restart(database):
    url = "/quotes/DQ-24106"
    async with client_for(database) as client:
        await client.post("/quotes/process-samples")
        for actor, action in [
            ("S03", "approve"),
            ("U04", "approve"),
            ("S03", "reject"),
        ]:
            response = await client.post(
                f"{url}/{action}",
                headers={"X-User-Id": actor},
                json={"reason": f"By {actor}"},
            )
            assert response.status_code == 200
        events = (await client.get(f"{url}/audit")).json()
        assert events == (await client.get("/audit?draft_id=DQ-24106")).json()
        assert [event["actor_id"] for event in events] == [
            "system",
            "S03",
            "U04",
            "S03",
        ]
        assert [event["action"] for event in events] == [
            "process",
            "approve",
            "approve",
            "reject",
        ]
        assert events[-1]["new_status"] == "rejected"
        assert events[-1]["new_approver_id"] is None
        for previous, event, decision in zip(
            events[:-1], events[1:], response.json()["decisions"], strict=True
        ):
            assert event["id"] > previous["id"]
            assert (
                event["previous_status"]
                == previous["new_status"]
                == decision["from_status"]
            )
            assert event["new_status"] == decision["to_status"]
            assert event["previous_approver_id"] == previous["new_approver_id"]
            assert event["timestamp"] == decision["decided_at"]
            assert event["reason"] == decision["reason"]
    async with client_for(database) as client:
        assert (await client.get(f"{url}/audit")).json() == events


async def test_concurrent_and_denied_requests_cannot_add_false_events(database):
    async with client_for(database) as client:
        await asyncio.gather(
            *(client.post("/quotes/process-samples") for _ in range(2))
        )
        url = "/quotes/DQ-24101"
        assert (
            await client.post(url + "/approve", headers={"X-User-Id": "S03"})
        ).status_code == 403
        responses = await asyncio.gather(
            *(
                client.post(url + "/approve", headers={"X-User-Id": "S01"})
                for _ in range(2)
            )
        )
        assert sorted(r.status_code for r in responses) == [200, 409]
        events = (await client.get("/audit")).json()
        assert len(events) == 11
        assert events[-1]["new_status"] == "approved"


async def test_receipts_include_duplicates_once(database, draft):
    async with client_for(database) as client:
        first = await client.post(
            "/approval-routing", json=draft, headers={"X-User-Id": "S02"}
        )
        assert first.status_code == 200
        for _ in range(2):
            retry = await client.post(
                "/approval-routing", json=draft | {"draft_id": "retry"}
            )
            assert retry.json()["status"] == "duplicate"
        events = (await client.get("/audit")).json()
        assert [
            (e["draft_id"], e["action"], e["actor_id"], e["new_status"]) for e in events
        ] == [
            ("submitted", "route", "S02", first.json()["status"]),
            ("retry", "route", "system", "duplicate"),
        ]


@pytest.mark.parametrize("action", ["process", "route", "approve", "reject"])
async def test_audit_failure_rolls_back_entire_action(database, draft, action):
    async with client_for(database) as client:
        if action in {"approve", "reject"}:
            await client.post("/quotes/process-samples")
        before = (await client.get("/quotes")).json()
        history = (await client.get("/audit")).json()
        with closing(sqlite3.connect(database)) as db, db:
            # Fail part way through processing to check rollback of earlier rows too.
            db.execute("""CREATE TRIGGER fail_audit BEFORE INSERT ON audit_events
                          WHEN NEW.action != 'process' OR NEW.draft_id='DQ-24105'
                          BEGIN SELECT RAISE(ABORT, 'audit failed'); END""")
        with pytest.raises(sqlite3.IntegrityError, match="audit failed"):
            if action == "process":
                await client.post("/quotes/process-samples")
            elif action == "route":
                await client.post("/approval-routing", json=draft)
            else:
                await client.post(
                    f"/quotes/DQ-24101/{action}", headers={"X-User-Id": "S01"}
                )
        assert (await client.get("/quotes")).json() == before
        assert (await client.get("/audit")).json() == history
        with closing(sqlite3.connect(database)) as db:
            assert db.execute("SELECT count(*) FROM quote_decisions").fetchone() == (0,)
            assert db.execute("SELECT count(*) FROM draft_receipts").fetchone() == (0,)


async def test_import_old_decisions_and_reconcile_unrecorded_assignment(database):
    async with client_for(database) as client:
        await client.post("/quotes/process-samples")
        approved = await client.post(
            "/quotes/DQ-24101/approve", headers={"X-User-Id": "S01"}
        )
        decision = approved.json()["decisions"][0]
    with closing(sqlite3.connect(database)) as db, db:
        # Simulate a database created before audit logging existed.
        db.execute("DROP TABLE audit_events")
        db.execute("""UPDATE quotes SET evaluation=json_set(evaluation,
                      '$.initial_routing.status', 'pending_approval',
                      '$.initial_routing.next_approver_id', 'U01') WHERE draft_id='DQ-24102'""")
        db.execute("""UPDATE quotes SET status='pending_approval',next_approver_id='U04',
                      evaluation=json_set(evaluation,
                      '$.initial_routing.status', 'pending_approval',
                      '$.initial_routing.next_approver_id', 'U04')
                      WHERE draft_id='DQ-24106'""")
    async with client_for(database) as client:
        events = (await client.get("/audit")).json()
        assert len(events) == 13
        approved, reconciled, reassigned = events[-3:]
        assert approved["action"] == "approve"
        assert approved["actor_id"] == "S01"
        assert approved["timestamp"] == decision["decided_at"]
        assert reconciled["action"] == "reconcile"
        assert reconciled["previous_approver_id"] == "U01"
        assert reconciled["new_approver_id"] == "S02"
        assert reassigned["action"] == "reassign"
        assert reassigned["previous_approver_id"] == "U04"
        assert reassigned["new_approver_id"] == "S03"
    async with client_for(database) as client:
        assert (await client.get("/audit")).json() == events


@pytest.mark.parametrize(
    "draft_id,specialist,approver,unauthorized",
    [
        ("DQ-24102", "S02", "U01", "U03"),  # Wrong region.
        ("DQ-24103", "S01", "U05", "U01"),  # Manager cannot replace VP.
        ("DQ-24106", "S03", "U04", "U02"),  # Absent primary cannot replace backup.
    ],
)
async def test_only_authorized_approvals_advance_history(
    database, draft_id, specialist, approver, unauthorized
):
    url = f"/quotes/{draft_id}"
    async with client_for(database) as client:
        (await client.post("/quotes/process-samples")).raise_for_status()
        history = (await client.get(f"{url}/audit")).raise_for_status().json()
        assert len(history) == 1
        assert history[0]["action"] == "process"
        assert history[0]["new_status"] == "specialist_review_required"
        assert history[0]["new_approver_id"] == specialist

        for actor, blocked, new_status, next_actor in [
            (specialist, approver, "pending_approval", approver),
            (approver, unauthorized, "pending_specialist_signoff", specialist),
            (specialist, approver, "approved", None),
        ]:
            before = (await client.get(url)).raise_for_status().json()
            denied = await client.post(f"{url}/approve", headers={"X-User-Id": blocked})
            assert denied.status_code == 403
            assert (await client.get(url)).json() == before
            assert (await client.get(f"{url}/audit")).json() == history

            reason = f"Confirmed {before['status']}"
            approved = await client.post(
                f"{url}/approve", headers={"X-User-Id": actor}, json={"reason": reason}
            )
            assert approved.status_code == 200
            decision = approved.json()["decisions"][-1]
            updated = (await client.get(f"{url}/audit")).raise_for_status().json()
            assert updated[:-1] == history
            event = updated[-1]
            assert event["id"] > history[-1]["id"]
            assert event["draft_id"] == draft_id
            assert event["action"] == "approve"
            assert event["actor_id"] == event["previous_approver_id"] == actor
            assert event["new_approver_id"] == next_actor
            assert event["previous_status"] == history[-1]["new_status"]
            assert event["new_status"] == new_status
            assert event["timestamp"] == decision["decided_at"]
            assert event["reason"] == reason
            history = updated

        repeated = await client.post(
            f"{url}/approve", headers={"X-User-Id": specialist}
        )
        assert repeated.status_code == 409
        assert (await client.get(url)).json() == approved.json()
    async with client_for(database) as restarted:
        assert (
            await restarted.get("/audit", params={"draft_id": draft_id})
        ).json() == history
        assert (await restarted.get(f"{url}/audit")).json() == history


async def test_withdrawn_backup_authority_cannot_create_audit_decision(database):
    url = "/quotes/DQ-24106"
    async with client_for(database) as client:
        (await client.post("/quotes/process-samples")).raise_for_status()
        reviewed = await client.post(f"{url}/approve", headers={"X-User-Id": "S03"})
        assert reviewed.json()["next_approver_id"] == "U04"
        before = (await client.get("/audit")).raise_for_status().json()
        # U02 returns to office, so the stored U04 assignment alone is insufficient.
        with closing(sqlite3.connect(database)) as db, db:
            db.execute("""UPDATE approvers SET out_of_office_from = NULL, out_of_office_to = NULL
                          WHERE approver_id = 'U02'""")
        for actor in ["U04", "U02"]:
            denied = await client.post(f"{url}/approve", headers={"X-User-Id": actor})
            assert denied.status_code == 403
        assert (await client.get(url)).json() == reviewed.json()
        assert (await client.get("/audit")).json() == before
