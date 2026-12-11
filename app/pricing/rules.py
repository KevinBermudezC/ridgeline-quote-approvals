"""Read-only quote previews using Ridgeline's sample clock and pricing policy."""

import sqlite3
from datetime import datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from zoneinfo import ZoneInfo

from .errors import PricingError
from .models import Draft, DraftLine, PricedLine, QuotePricing
from .models.review_limits import ReviewLimits

REFERENCE_TIME = datetime(2026, 10, 12, 9, 30, tzinfo=ZoneInfo("America/Chicago"))
DEFAULT_LIMITS = ReviewLimits(
    min_extraction_confidence=Decimal("0.85"), max_export_age_hours=36
)
CENT = Decimal("0.01")


def _price_line(
    db: sqlite3.Connection,
    customer_id: str,
    line: DraftLine,
    today: str,
    factor: Decimal,
    limits: ReviewLimits,
) -> PricedLine:
    product = db.execute(
        "SELECT unit, list_price FROM products WHERE part_number = ?",
        (line.part_number,),
    ).fetchone()
    if product is None:
        raise PricingError(f"Unknown part {line.part_number}")
    unit, price = product
    if unit != line.unit:
        raise PricingError(f"{line.part_number} requires unit {unit}")

    contracts = db.execute(
        """SELECT contract_price, valid_to FROM contract_prices
           WHERE customer_id = ? AND part_number = ? AND valid_from <= ?""",
        (customer_id, line.part_number, today),
    ).fetchall()
    active = [Decimal(value) for value, end in contracts if end >= today]
    if len(active) > 1:
        raise PricingError(
            f"Overlapping contracts for {customer_id} and {line.part_number}"
        )

    flags = []
    if contracts and not active:
        flags.append("expired_contract")
    if line.extraction_confidence < limits.min_extraction_confidence:
        flags.append("low_extraction_confidence")

    list_price = Decimal(price)
    unit_price = active[0] if active else list_price
    return PricedLine(
        **line.model_dump(),
        list_price=list_price,
        unit_price=unit_price,
        price_source="contract" if active else "list",
        unrounded_net_total=unit_price * line.quantity * factor,
        flags=flags,
    )


def price_quote(
    db: sqlite3.Connection,
    draft: Draft,
    as_of: datetime = REFERENCE_TIME,
    *,
    limits: ReviewLimits = DEFAULT_LIMITS,
) -> QuotePricing:
    if not db.execute(
        "SELECT 1 FROM customers WHERE customer_id = ?", (draft.customer_id,)
    ).fetchone():
        raise PricingError(f"Unknown customer {draft.customer_id}")

    exported_at = db.execute("SELECT exported_at FROM export_metadata").fetchone()[0]
    flags = []
    if as_of - datetime.fromisoformat(exported_at) > timedelta(
        hours=limits.max_export_age_hours
    ):
        flags.append("stale_reporting_export")

    today = as_of.astimezone(REFERENCE_TIME.tzinfo).date().isoformat()
    factor = 1 - draft.proposed_discount_pct / 100
    lines = [
        _price_line(db, draft.customer_id, line, today, factor, limits)
        for line in draft.lines
    ]
    list_total = sum(line.list_price * line.quantity for line in lines)
    if not list_total:
        raise PricingError("Cannot calculate effective discount for a zero list total")
    base_total = sum(line.unit_price * line.quantity for line in lines)
    net = sum(line.unrounded_net_total for line in lines)
    try:
        rounded_net = net.quantize(CENT, rounding=ROUND_HALF_UP)
    except InvalidOperation as exc:
        raise PricingError("Quote total exceeds supported decimal precision") from exc
    return QuotePricing(
        draft_id=draft.draft_id,
        customer_id=draft.customer_id,
        priced_at=as_of,
        proposed_discount_pct=draft.proposed_discount_pct,
        lines=lines,
        list_total=list_total,
        base_total=base_total,
        unrounded_net_total=net,
        net_total=rounded_net,
        effective_discount_pct=(1 - net / list_total) * 100,
        flags=flags,
    )
