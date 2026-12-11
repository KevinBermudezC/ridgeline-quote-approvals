"""Build a routing plan without sending a quote or creating approval requests."""

import json
import sqlite3
from decimal import Decimal
from pathlib import Path

from app.database import read_snapshot
from app.duplicates.service import DuplicateService
from app.inventory import StockSnapshot
from app.pricing import price_quote
from app.pricing.models import QuotePricing

from .errors import RoutingError
from .models.approval_draft import ApprovalDraft
from .models.approver import Approver
from .models.duplicate import Duplicate
from .models.policy import ApprovalPolicy
from .models.routing_decision import RoutingDecision
from .rules import approval_level, assign, duplicate_of, escalation_for, review_flags
from .stock import StockLookup, lookup_for_review

Decision = RoutingDecision | Duplicate


def load_approvers(db: sqlite3.Connection) -> dict[str, Approver]:
    """Read the imported approvers.csv directory in the caller's transaction."""
    cursor = db.cursor()
    cursor.row_factory = sqlite3.Row
    return {
        row["approver_id"]: Approver.model_validate(dict(row))
        for row in cursor.execute("SELECT * FROM approvers")
    }


def load_drafts(path: Path) -> dict[str, ApprovalDraft]:
    raw = json.loads(path.read_text(encoding="utf-8"), parse_float=Decimal)
    drafts = [ApprovalDraft.model_validate(item) for item in raw["drafts"]]
    by_id = {draft.draft_id: draft for draft in drafts}
    if len(by_id) != len(drafts):
        raise ValueError("Draft IDs must be unique in the input file")
    return by_id


class ApprovalService:
    def __init__(
        self,
        database: Path,
        drafts: dict[str, ApprovalDraft],
        policy: ApprovalPolicy,
        lookup: StockLookup,
    ):
        self.database = database
        self.drafts = drafts
        self.policy = policy
        self.lookup = lookup
        self.duplicates = DuplicateService(database, drafts, policy)

    def route_sample(self, draft_id: str) -> Decision | None:
        draft = self.drafts.get(draft_id)
        if draft is None:
            return None
        decision, _ = self.evaluate_sample(draft)
        return decision

    def evaluate_sample(
        self, draft: ApprovalDraft, *, stock: StockSnapshot | None = None
    ) -> tuple[Decision, QuotePricing | None]:
        """Preview a draft without recording a submission or pricing duplicates."""
        original = duplicate_of(draft, self.drafts.values(), self.policy)
        if original:
            return Duplicate(draft_id=draft.draft_id, duplicate_of=original), None
        return self._plan(draft, stock=stock)

    def route(self, draft: ApprovalDraft, actor_id: str = "system") -> Decision:
        original = self.duplicates.record(draft, actor_id=actor_id, plan=None)
        if original:
            return Duplicate(draft_id=draft.draft_id, duplicate_of=original)

        # Validate outside the transaction, then check for concurrent submissions.
        plan, _ = self._plan(draft)
        original = self.duplicates.record(draft, actor_id=actor_id, plan=plan)
        if original:
            return Duplicate(draft_id=draft.draft_id, duplicate_of=original)
        return plan

    def _plan(
        self, draft: ApprovalDraft, *, stock: StockSnapshot | None = None
    ) -> tuple[RoutingDecision, QuotePricing]:
        with read_snapshot(self.database) as db:
            quote = price_quote(db, draft, limits=self.policy.pricing_review)
            region = db.execute(
                "SELECT region FROM customers WHERE customer_id = ?",
                (draft.customer_id,),
            ).fetchone()[0]
            if not region:
                raise RoutingError(f"Missing region for {draft.customer_id}")
            directory = load_approvers(db)

        today = quote.priced_at.date()
        preparer = directory.get(draft.prepared_by)
        if preparer is None or preparer.role != "quote_specialist":
            raise RoutingError("prepared_by must identify a quote specialist")
        specialist = assign(preparer.approver_id, directory, today)
        role, reasons = approval_level(
            quote.effective_discount_pct, quote.unrounded_net_total, self.policy
        )
        escalation = escalation_for(role, region, directory, today)
        if stock is None:
            parts = list(dict.fromkeys(line.part_number for line in quote.lines))
            stock = lookup_for_review(self.lookup, parts)
        flags = review_flags(quote, stock, self.policy)

        status = (
            "specialist_review_required"
            if flags or escalation
            else "pending_specialist_signoff"
        )

        decision = RoutingDecision(
            draft_id=draft.draft_id,
            evaluated_at=quote.priced_at,
            customer_region=region,
            net_total=quote.net_total,
            unrounded_net_total=quote.unrounded_net_total,
            effective_discount_pct=quote.effective_discount_pct,
            required_role=role,
            reasons=reasons,
            review_flags=flags,
            specialist=specialist,
            escalation=escalation,
            next_approver_id=specialist.approver_id,
            status=status,
        )
        return decision, quote
