from datetime import datetime
from typing import Literal

from pydantic import BaseModel

QuoteStatus = Literal[
    "specialist_review_required",
    "pending_approval",
    "pending_specialist_signoff",
    "approved",
    "rejected",
    "duplicate",
]


class QuoteSummary(BaseModel):
    draft_id: str
    rfq_id: str
    customer_id: str
    status: QuoteStatus
    next_approver_id: str | None
    net_total: str | None
    effective_discount_pct: str | None
    approver_id: str | None
    specialist_review_flags: list[dict[str, str | int | None]] | None
    duplicate_of: str | None
    processed_at: datetime
