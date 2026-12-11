import sqlite3
from contextlib import closing
from datetime import timedelta
from decimal import Decimal

import pytest

from app.database import load_export
from app.pricing.errors import PricingError
from app.pricing.models import Draft
from app.pricing.rules import REFERENCE_TIME, price_quote


@pytest.fixture
def db(tmp_path):
    path = tmp_path / "test.sqlite3"
    load_export(path)
    with closing(sqlite3.connect(path)) as connection:
        yield connection


@pytest.fixture
def draft():
    return Draft(
        draft_id="test",
        customer_id="C1002",
        proposed_discount_pct="5",
        lines=[
            {
                "line": 1,
                "part_number": "RL104165",
                "quantity": 1,
                "unit": "EA",
                "extraction_confidence": "0.85",
            }
        ],
    )


@pytest.mark.parametrize(
    "start,end,source,flags",
    [
        ("2026-10-12", "2026-10-13", "contract", []),
        ("2026-10-11", "2026-10-12", "contract", []),
        ("2026-10-10", "2026-10-11", "list", ["expired_contract"]),
        ("2026-10-13", "2026-10-14", "list", []),
    ],
)
def test_contract_dates_are_inclusive(db, draft, start, end, source, flags):
    db.execute(
        "INSERT INTO contract_prices VALUES ('C1002','RL104165','8.00',?,?)",
        (start, end),
    )
    line = price_quote(db, draft).lines[0]
    assert line.price_source == source
    assert line.unit_price == Decimal("8.00" if source == "contract" else "9.30")
    assert line.flags == flags


def test_active_contract_takes_priority_over_expired_history(db, draft):
    db.executemany(
        "INSERT INTO contract_prices VALUES ('C1002','RL104165',?,?,?)",
        [("6.50", "2025-01-01", "2025-12-31"), ("8.00", "2026-01-01", "2026-12-31")],
    )
    result = price_quote(db, draft)
    assert result.lines[0].flags == []
    assert result.net_total == Decimal("7.60")
    db.execute(
        "INSERT INTO contract_prices VALUES ('C1002','RL104165','7.00','2026-10-12','2026-10-12')"
    )
    with pytest.raises(PricingError, match="Overlapping"):
        price_quote(db, draft)


def test_discount_uses_unrounded_amount_and_rounds_only_once(db, draft):
    result = price_quote(db, draft)
    assert result.unrounded_net_total == Decimal("8.835")
    assert result.net_total == Decimal("8.84")
    assert result.effective_discount_pct == Decimal(5)
    draft.lines.append(draft.lines[0].model_copy(update={"line": 2}))
    assert price_quote(db, draft).net_total == Decimal("17.67")


def test_export_freshness_boundary(db, draft):
    boundary = REFERENCE_TIME + timedelta(hours=4, minutes=30)
    assert price_quote(db, draft, boundary).flags == []
    assert price_quote(db, draft, boundary + timedelta(seconds=1)).flags == [
        "stale_reporting_export"
    ]


def test_mixed_prices_use_quantities_and_only_this_customers_contract(db, draft):
    db.executemany(
        "UPDATE products SET list_price = ? WHERE part_number = ?",
        [("100.00", "RL104165"), ("50.00", "RL134671")],
    )
    db.executemany(
        "INSERT INTO contract_prices VALUES (?, ?, ?, '2026-10-12', '2026-10-12')",
        [("C1002", "RL104165", "80.00"), ("C1004", "RL134671", "10.00")],
    )
    draft.proposed_discount_pct = Decimal(10)
    draft.lines[0].quantity = 3
    draft.lines.append(
        draft.lines[0].model_copy(
            update={"line": 2, "part_number": "RL134671", "quantity": 2}
        )
    )
    result = price_quote(db, draft)
    assert [(line.price_source, line.unrounded_net_total) for line in result.lines] == [
        ("contract", Decimal("216.00")),
        ("list", Decimal("90.00")),
    ]
    assert result.list_total == Decimal("400.00")
    assert result.base_total == Decimal("340.00")
    assert result.net_total == Decimal("306.00")
    assert result.effective_discount_pct == Decimal("23.5")


@pytest.mark.parametrize("discount,net", [(0, "9.30"), (100, "0.00")])
def test_zero_and_full_discount(db, draft, discount, net):
    draft.proposed_discount_pct = Decimal(discount)
    quote = price_quote(db, draft)
    assert quote.net_total == Decimal(net)
    assert quote.effective_discount_pct == Decimal(discount)


@pytest.mark.parametrize(
    "confidence,flags",
    [("0.849999", ["low_extraction_confidence"]), ("0.85", []), ("0.850001", [])],
)
def test_confidence_boundary(db, draft, confidence, flags):
    draft.lines[0].extraction_confidence = Decimal(confidence)
    assert price_quote(db, draft).lines[0].flags == flags


def test_zero_list_total_has_no_defined_effective_discount(db, draft):
    db.execute("UPDATE products SET list_price = '0.00' WHERE part_number = 'RL104165'")
    with pytest.raises(PricingError, match="zero list total"):
        price_quote(db, draft)
