from app.approvals.errors import RoutingError
from app.approvals.models.approver import Approver
from app.approvals.models.duplicate import Duplicate
from app.approvals.rules import assign, escalation_for

from .errors import QuoteError
from .models.decision_record import Action
from .models.detail import QuoteDetail
from .models.summary import QuoteStatus


def transition(
    quote: QuoteDetail,
    directory: dict[str, Approver],
    actor_id: str,
    action: Action,
) -> tuple[QuoteStatus, str | None]:
    """Validate the saved step and the current CSV assignment before advancing."""
    status, routing = quote.status, quote.initial_routing
    if isinstance(routing, Duplicate) or status in {
        "approved",
        "rejected",
        "duplicate",
    }:
        raise QuoteError("conflict", f"Cannot {action} a {status} quote")
    actor = directory.get(actor_id)
    if actor is None or quote.next_approver_id != actor_id:
        raise QuoteError("forbidden", "Only the currently assigned approver may decide")

    if any(event.from_status == status for event in quote.decisions):
        raise QuoteError("conflict", "This step already has a decision")
    approvals = {
        event.from_status: event.actor_id
        for event in quote.decisions
        if event.action == "approve"
    }
    if (
        status == "pending_approval"
        and approvals.get("specialist_review_required")
        != routing.specialist.approver_id
    ):
        raise QuoteError("conflict", "Specialist review must precede escalation")
    if (
        status == "pending_specialist_signoff"
        and routing.escalation
        and approvals.get("pending_approval") != routing.escalation.approver_id
    ):
        raise QuoteError("conflict", "Escalation approval is required before sign-off")

    # Recheck role, region, and backup eligibility at the official evaluation date.
    today = routing.evaluated_at.date()
    try:
        if status == "pending_approval":
            saved = routing.escalation
            current = escalation_for(
                routing.required_role, routing.customer_region, directory, today
            )
        else:
            saved = routing.specialist
            if actor.role != "quote_specialist":
                raise QuoteError("forbidden", "This step requires a quote specialist")
            current = assign(quote.draft.prepared_by, directory, today)
    except RoutingError as exc:
        raise QuoteError("forbidden", "No eligible assignment for this step") from exc
    if (
        not saved
        or not current
        or saved.approver_id != actor_id
        or current.approver_id != actor_id
    ):
        raise QuoteError("forbidden", "Approver is ineligible for this step")

    if action == "reject":
        return "rejected", None
    if status == "specialist_review_required" and routing.escalation:
        return "pending_approval", routing.escalation.approver_id
    if status == "pending_approval":
        return "pending_specialist_signoff", routing.specialist.approver_id
    return "approved", None
