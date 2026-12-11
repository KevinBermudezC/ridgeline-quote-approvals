from datetime import date, timedelta
from decimal import Decimal

import pytest
from pydantic import ValidationError

from app.approvals.errors import RoutingError
from app.approvals.models.approver import Approver
from app.approvals.models.policy import ApprovalPolicy
from app.approvals.models.stock_reading import StockReading
from app.approvals.rules import approval_level, assign, duplicate_of, review_flags
from app.approvals.service import load_drafts
from app.database import DATA, load_export, read_snapshot
from app.pricing import REFERENCE_TIME, price_quote

POLICY = ApprovalPolicy.load()
TODAY = REFERENCE_TIME.date()


@pytest.mark.parametrize(
    "discount,net,role",
    [
        ("15", "24999.99", "quote_specialist"),
        ("15", "25000", "regional_manager"),
        ("15.00001", "100", "regional_manager"),
        ("25", "25000", "regional_manager"),
        ("25.00001", "25001", "vp_sales"),
        ("30", "100", "vp_sales"),
    ],
)
def test_thresholds(discount, net, role):
    assert approval_level(Decimal(discount), Decimal(net), POLICY)[0] == role


def test_reject_invalid_config():
    for change in [
        {"vp_discount_above_pct": "15"},
        {"manager_net_at_least": "-1"},
        {"max_stock_age_hours": 0},
        {"unknown_setting": True},
    ]:
        with pytest.raises(ValidationError):
            ApprovalPolicy.model_validate(POLICY.model_dump() | change)


def specialist(key, backup=None, away=False):
    return Approver(
        approver_id=key,
        name=key,
        role="quote_specialist",
        region="ALL",
        backup_approver_id=backup,
        out_of_office_from=TODAY if away else None,
        out_of_office_to=date(2026, 10, 16) if away else None,
    )


def test_backup_chain_includes_both_absence_boundaries_and_stops_at_available_person():
    directory = {
        "a": specialist("a", "b", away=True),
        "b": specialist("b", "c", away=True),
        "c": specialist("c", "a"),
    }
    for day in [TODAY, date(2026, 10, 16)]:
        assignment = assign("a", directory, day)
        assert assignment.approver_id == "c"
        assert assignment.backup_chain == ["b", "c"]
    assert assign("a", directory, date(2026, 10, 17)).approver_id == "a"


@pytest.mark.parametrize("backup", ["a", "unknown", None])
def test_unresolvable_backup_never_auto_approves(backup):
    with pytest.raises(RoutingError):
        assign("a", {"a": specialist("a", backup, away=True)}, TODAY)


def test_duplicate_uses_rfq_and_lines_in_window():
    drafts = load_drafts(DATA / "draft_quotes.json")
    original, retry = drafts["DQ-24102"], drafts["DQ-24110"]
    retry.lines.reverse()
    retry.created_at = original.created_at + timedelta(hours=24)
    assert duplicate_of(retry, [original], POLICY) == original.draft_id
    retry.created_at += timedelta(seconds=1)
    assert duplicate_of(retry, [original], POLICY) is None
    retry.created_at = original.created_at + timedelta(minutes=1)
    retry.lines[0].quantity += 1
    assert duplicate_of(retry, [original], POLICY) is None


def test_stock_boundary_and_multiple_flags_per_line(tmp_path):
    database = tmp_path / "export.sqlite3"
    load_export(database)
    draft = load_drafts(DATA / "draft_quotes.json")["DQ-24101"]
    draft.lines = draft.lines[:1]
    with read_snapshot(database) as db:
        quote = price_quote(db, draft)
    part = draft.lines[0].part_number
    reading = StockReading(
        part_number=part,
        warehouses={"DAL": 0, "PHX": 1},
        as_of=REFERENCE_TIME - timedelta(hours=24),
    )
    assert review_flags(quote, {part: reading}, POLICY) == []
    reading.warehouses["PHX"] = 0
    reading.as_of -= timedelta(seconds=1)
    assert [flag.code for flag in review_flags(quote, {part: reading}, POLICY)] == [
        "out_of_stock",
        "stale_stock",
    ]
    assert review_flags(quote, {}, POLICY)[0].code == "stock_unavailable"
