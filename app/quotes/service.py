from datetime import UTC, datetime

from app.approvals.service import ApprovalService, load_approvers
from app.database import read_snapshot
from app.process.service import evaluate_drafts

from . import repository
from .models.decision_record import Action, DecisionRecord
from .models.decision_request import DecisionRequest
from .models.detail import QuoteDetail
from .models.summary import QuoteSummary
from .rules import transition


class QuoteService:
    def __init__(self, approvals: ApprovalService):
        self.approvals = approvals
        self.database = approvals.database
        repository.initialize(self.database)

    def process_samples(self, actor_id: str = "system") -> list[QuoteSummary]:
        # Finish remote inventory calls before opening the write transaction.
        existing = repository.existing_ids(self.database)
        evaluations = evaluate_drafts(self.approvals, skip=existing)
        if evaluations:
            positions = {key: i for i, key in enumerate(self.approvals.drafts)}
            repository.insert_samples(self.database, evaluations, positions, actor_id)
        return self.list_quotes()

    def list_quotes(self) -> list[QuoteSummary]:
        return repository.list_quotes(self.database)

    def get_quote(self, draft_id: str) -> QuoteDetail:
        with read_snapshot(self.database) as db:
            return repository.detail(db, draft_id)

    def decide(
        self,
        draft_id: str,
        action: Action,
        actor_id: str,
        request: DecisionRequest | None,
    ) -> QuoteDetail:
        # Lock before reading the assignment so concurrent decisions cannot race.
        with repository.write_transaction(self.database) as db:
            quote = repository.detail(db, draft_id)
            status, next_id = transition(quote, load_approvers(db), actor_id, action)
            record = DecisionRecord(
                action=action,
                actor_id=actor_id,
                reason=request.reason if request else None,
                decided_at=datetime.now(UTC),
                from_status=quote.status,
                to_status=status,
                next_approver_id=next_id,
            )
            repository.save_decision(db, draft_id, record)
            return repository.detail(db, draft_id)
