import asyncio
import json
import sqlite3
from contextlib import asynccontextmanager, closing
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from app.approvals.models.approval_draft import ApprovalDraft
from app.approvals.models.policy import ApprovalPolicy
from app.database import DATA
from app.duplicates.rules import duplicate_of, line_signature
from app.main import create_app


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
def draft():
    item = json.loads((DATA / "draft_quotes.json").read_text())["drafts"][0]
    return item | {"rfq_id": "RFQ-new", "draft_id": "first"}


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


def retry(draft, elapsed, key="retry"):
    received = datetime.fromisoformat(draft["created_at"]).astimezone(UTC) + elapsed
    return draft | {"draft_id": key, "created_at": received.isoformat()}


def test_line_identity_preserves_multiplicity_and_excludes_metadata(draft):
    original = ApprovalDraft.model_validate(draft)
    changed = original.model_copy(deep=True)
    changed.lines.reverse()
    changed.lines[0].line = 9
    changed.lines[0].extraction_confidence = 0
    assert line_signature(changed) == line_signature(original)
    changed.lines.append(changed.lines[0])
    assert line_signature(changed) != line_signature(original)


@pytest.mark.parametrize(
    "field,value", [("part_number", "RL171482"), ("unit", "BX"), ("quantity", 31)]
)
def test_changed_line_does_not_match(draft, field, value):
    original = ApprovalDraft.model_validate(draft)
    other = ApprovalDraft.model_validate(retry(draft, timedelta(minutes=1)))
    setattr(other.lines[0], field, value)
    assert duplicate_of(other, [original], ApprovalPolicy.load()) is None


@pytest.mark.anyio
@pytest.mark.parametrize(
    "elapsed,duplicate",
    [
        (timedelta(0), True),
        (timedelta(hours=24), True),
        (timedelta(hours=24, microseconds=1), False),
        (timedelta(seconds=-1), False),
    ],
)
async def test_receipt_window_across_timezones(tmp_path, draft, elapsed, duplicate):
    async with client_for(tmp_path / "db.sqlite3") as client:
        initial = await client.post("/approval-routing", json=draft)
        assert initial.json()["next_approver_id"] == "S01"
        response = await client.post("/approval-routing", json=retry(draft, elapsed))
        assert response.status_code == 200
        assert (response.json()["status"] == "duplicate") == duplicate


@pytest.mark.anyio
async def test_history_survives_reload_and_tracks_original(tmp_path, draft):
    path = tmp_path / "db.sqlite3"
    async with client_for(path) as client:
        assert (await client.post("/approval-routing", json=draft)).status_code == 200
    async with client_for(path) as client:
        draft["lines"].reverse()
        for key, hours in [("retry1", 23), ("retry2", 25)]:
            payload = retry(draft, timedelta(hours=hours), key)
            response = await client.post("/approval-routing", json=payload)
            assert response.json() == {
                "draft_id": key,
                "status": "duplicate",
                "duplicate_of": "first",
                "next_approver_id": None,
            }


@pytest.mark.anyio
async def test_different_rfq_or_lines_and_failed_attempt_do_not_block_routing(
    tmp_path, draft
):
    async with client_for(tmp_path / "db.sqlite3") as client:
        bad = draft | {"prepared_by": "missing"}
        assert (await client.post("/approval-routing", json=bad)).status_code == 409
        changed = retry(draft, timedelta(minutes=2), "changed")
        changed["lines"] = changed["lines"][1:]
        for item in [
            retry(draft, timedelta(minutes=1)),
            draft | {"rfq_id": "RFQ-other", "draft_id": "different"},
            changed,
        ]:
            response = await client.post("/approval-routing", json=item)
            assert response.json()["status"] == "pending_specialist_signoff"


@pytest.mark.anyio
async def test_concurrent_retries_return_one_plan(tmp_path, draft):
    path = tmp_path / "db.sqlite3"
    async with client_for(path) as client:
        responses = await asyncio.gather(
            *(
                client.post("/approval-routing", json=draft | {"draft_id": f"D-{i}"})
                for i in range(8)
            )
        )
        decisions = [response.json() for response in responses]
        originals = [d["draft_id"] for d in decisions if d["status"] != "duplicate"]
        assert len(originals) == 1
        assert sum(d.get("duplicate_of") == originals[0] for d in decisions) == 7
        replay = await client.post(
            "/approval-routing", json=draft | {"draft_id": originals[0]}
        )
        assert replay.json()["status"] == "duplicate"
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT COUNT(*) FROM draft_receipts").fetchone() == (8,)


@pytest.mark.anyio
async def test_sample_retry_links_to_original_without_recording_previews(tmp_path):
    path = tmp_path / "receipts.sqlite3"
    samples = json.loads((DATA / "draft_quotes.json").read_text())["drafts"]
    resubmission = next(item for item in samples if item["draft_id"] == "DQ-24110")
    async with client_for(path) as client:
        preview = await client.get("/drafts/DQ-24110/approval-routing")
        with closing(sqlite3.connect(path)) as db:
            assert db.execute("SELECT COUNT(*) FROM draft_receipts").fetchone() == (0,)
        posted = await client.post("/approval-routing", json=resubmission)
        assert posted.status_code == preview.status_code == 200
        assert posted.json() == preview.json()
        assert posted.json()["duplicate_of"] == "DQ-24102"
        assert posted.json()["next_approver_id"] is None


@pytest.mark.anyio
async def test_replay_with_same_id_stores_one_receipt(tmp_path, draft):
    path = tmp_path / "receipts.sqlite3"
    async with client_for(path) as client:
        original = await client.post("/approval-routing", json=draft)
        replay = await client.post("/approval-routing", json=draft)
        assert original.json()["status"] == "pending_specialist_signoff"
        assert replay.json()["status"] == "duplicate"
        assert replay.json()["duplicate_of"] == draft["draft_id"]
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT COUNT(*) FROM draft_receipts").fetchone() == (1,)


@pytest.mark.anyio
@pytest.mark.parametrize("change", ["quantity", "extra_line", "metadata"])
async def test_persisted_line_comparison(tmp_path, draft, change):
    async with client_for(tmp_path / "receipts.sqlite3") as client:
        original = await client.post("/approval-routing", json=draft)
        assert original.status_code == 200
        candidate = retry(draft, timedelta(hours=23, minutes=59, seconds=59))
        lines = candidate["lines"]
        if change == "quantity":
            lines[0]["quantity"] += 1
        elif change == "extra_line":
            lines.append(lines[0] | {"line": 4})
        else:
            lines.reverse()
            lines[0].update(line=7, extraction_confidence="0.90")
            candidate["proposed_discount_pct"] = "30"
        response = await client.post("/approval-routing", json=candidate)
        assert response.status_code == 200
        if change == "metadata":
            assert response.json()["duplicate_of"] == draft["draft_id"]
            assert response.json()["next_approver_id"] is None
        else:
            assert response.json()["status"] == "pending_specialist_signoff"
