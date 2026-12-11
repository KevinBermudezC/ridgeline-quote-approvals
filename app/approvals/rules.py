"""Approval decisions for a priced draft. No HTTP calls or database writes."""

from datetime import date, timedelta
from decimal import Decimal

from app.duplicates.rules import duplicate_of
from app.pricing.models import QuotePricing

from .errors import RoutingError
from .models.approver import Approver
from .models.assignment import Assignment
from .models.policy import ApprovalPolicy
from .models.review_flag import ReviewFlag
from .models.routing_decision import ApprovalRole
from .stock import StockSnapshot

__all__ = ["approval_level", "assign", "duplicate_of", "escalation_for", "review_flags"]


def approval_level(
    discount_pct: Decimal, net: Decimal, policy: ApprovalPolicy
) -> tuple[ApprovalRole, list[str]]:
    # The VP threshold takes precedence even for a high-value quote.
    if discount_pct > policy.vp_discount_above_pct:
        return "vp_sales", ["vp_discount"]
    reasons = []
    if discount_pct > policy.manager_discount_above_pct:
        reasons.append("manager_discount")
    if net >= policy.manager_net_at_least:
        reasons.append("high_net_total")
    if reasons:
        return "regional_manager", reasons
    return "quote_specialist", ["specialist_only"]


def assign(primary: str, directory: dict[str, Approver], today: date) -> Assignment:
    current = primary
    chain = []
    while True:
        if current in chain:
            raise RoutingError(f"Backup cycle for {primary}")
        chain.append(current)
        person = directory.get(current)
        if person is None:
            raise RoutingError(f"Missing approver {current}")
        if not person.is_out(today):
            if (
                directory[primary].role == "quote_specialist"
                and person.role != "quote_specialist"
            ):
                raise RoutingError("Final sign-off requires a quote specialist")
            return Assignment(
                primary_approver_id=primary,
                approver_id=current,
                name=person.name,
                role=person.role,
                backup_chain=chain[1:],
            )
        if not person.backup_approver_id:
            raise RoutingError(f"No available backup for {current}")
        current = person.backup_approver_id


def escalation_for(
    role: ApprovalRole, region: str, directory: dict[str, Approver], today: date
) -> Assignment | None:
    if role == "quote_specialist":
        return None
    target_region = region if role == "regional_manager" else "ALL"
    matches = [
        person.approver_id
        for person in directory.values()
        if person.role == role and person.region == target_region
    ]
    if len(matches) != 1:
        raise RoutingError(
            f"Expected one {role} for {target_region}, found {len(matches)}"
        )
    return assign(matches[0], directory, today)


def review_flags(
    quote: QuotePricing, stock: StockSnapshot, policy: ApprovalPolicy
) -> list[ReviewFlag]:
    flags = [ReviewFlag(code=code) for code in quote.flags]
    for line in quote.lines:
        codes = list(line.flags)
        part = line.part_number
        reading = stock.get(part)
        if part not in stock:
            codes.append("stock_unavailable")
        elif reading is None:
            codes.append("stock_not_found")
        else:
            if not any(reading.warehouses.values()):
                codes.append("out_of_stock")
            if quote.priced_at - reading.as_of > timedelta(
                hours=policy.max_stock_age_hours
            ):
                codes.append("stale_stock")
        flags.extend(
            ReviewFlag(code=code, line=line.line, part_number=part) for code in codes
        )
    return flags
