import json
import re
import shutil
from collections import Counter

import pytest

from app.approvals.models.policy import ApprovalPolicy
from app.approvals.service import ApprovalService, load_drafts
from app.approvals.stock import fixture_lookup
from app.database import DATA, load_export
from app.pricing.errors import PricingError
from app.process.service import process_drafts, run_batch


def test_export_is_repeatable_and_preserves_file_order(tmp_path):
    source = tmp_path / "data"
    shutil.copytree(DATA, source)
    draft_file = source / "draft_quotes.json"
    drafts = json.loads(draft_file.read_text())["drafts"]
    # Put the retry before its original in the file, keeping their receipt times.
    drafts.reverse()
    draft_file.write_text(json.dumps({"drafts": drafts}))
    output = tmp_path / "outputs" / "routing_results.json"
    run_batch(data_dir=source, output=output)
    first = output.read_bytes()
    run_batch(data_dir=source, output=output)
    assert output.read_bytes() == first
    rows = json.loads(first)
    assert [row["draft_id"] for row in rows] == [draft["draft_id"] for draft in drafts]
    assert rows[0] == {
        "draft_id": "DQ-24110",
        "status": "duplicate",
        "net_total": None,
        "effective_discount_pct": None,
        "approver_id": None,
        "specialist_review_flags": None,
        "duplicate_of": "DQ-24102",
    }
    assert Counter(row["status"] for row in rows) == {
        "specialits_only": 3,
        "approver_required": 6,
        "duplicate": 1,
    }
    for row in rows[1:]:
        assert list(row) == list(rows[0])
        assert row["duplicate_of"] is None
        assert re.fullmatch(r"\d+\.\d{2}", row["net_total"])
        assert re.fullmatch(r"\d+\.\d{2}", row["effective_discount_pct"])
        assert (row["approver_id"] is None) == (row["status"] == "specialits_only")
        assert all(
            set(flag) == {"line", "reason"} for flag in row["specialist_review_flags"]
        )
    assert sum(bool(row["specialist_review_flags"]) for row in rows) == 6
    assert rows[-1]["specialist_review_flags"] == []
    mixed = next(row for row in rows if row["draft_id"] == "DQ-24107")
    assert mixed == {
        "draft_id": "DQ-24107",
        "status": "approver_required",
        "net_total": "456.54",
        "effective_discount_pct": "15.38",
        "approver_id": "U01",
        "specialist_review_flags": [{"line": 1, "reason": "expired_contract"}],
        "duplicate_of": None,
    }

    drafts[-1]["customer_id"] = "unknown"
    draft_file.write_text(json.dumps({"drafts": drafts}))
    with pytest.raises(PricingError):
        run_batch(data_dir=source, output=output)
    assert output.read_bytes() == first


@pytest.mark.parametrize("unavailable", [False, True])
def test_one_inventory_snapshot_for_the_entire_batch(tmp_path, unavailable):
    database = tmp_path / "batch.sqlite3"
    load_export(database)
    drafts = load_drafts(DATA / "draft_quotes.json")
    read_fixture = fixture_lookup(DATA / "stock_fixture.json")
    calls = []

    def lookup(parts):
        calls.append(parts)
        if unavailable:
            raise TimeoutError("failed stock lookup")
        return read_fixture(parts)

    results = process_drafts(
        ApprovalService(database, drafts, ApprovalPolicy.load(), lookup)
    )
    assert len(calls) == 1
    assert len(calls[0]) == len(set(calls[0])) == 30
    assert [row["draft_id"] for row in results] == list(drafts)
    assert results[9]["status"] == "duplicate"
    assert results[5]["net_total"] == "47652.00"
    assert results[5]["approver_id"] == "U04"
    assert results[2]["approver_id"] == "U05"
    if unavailable:
        for row in results[:9]:
            affected = [
                flag["line"]
                for flag in row["specialist_review_flags"]
                if flag["reason"] == "stock_unavailable"
            ]
            assert affected == [line.line for line in drafts[row["draft_id"]].lines]
    else:
        assert results[2]["specialist_review_flags"] == [
            {"line": 3, "reason": "stock_not_found"}
        ]
        assert results[3]["specialist_review_flags"] == [
            {"line": 1, "reason": "stale_stock"}
        ]
        assert results[7]["specialist_review_flags"] == [
            {"line": 1, "reason": "out_of_stock"}
        ]
        assert results[8]["specialist_review_flags"] == [
            {"line": 3, "reason": "low_extraction_confidence"},
            {"line": 6, "reason": "stale_stock"},
        ]
