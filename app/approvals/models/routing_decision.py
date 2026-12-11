from datetime import datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel

from .assignment import Assignment
from .review_flag import ReviewFlag

ApprovalRole = Literal["quote_specialist", "regional_manager", "vp_sales"]


class RoutingDecision(BaseModel):
    draft_id: str
    evaluated_at: datetime
    customer_region: str
    net_total: Decimal
    unrounded_net_total: Decimal
    effective_discount_pct: Decimal
    required_role: ApprovalRole
    reasons: list[str]
    review_flags: list[ReviewFlag]
    specialist: Assignment
    specialist_signoff_required: Literal[True] = True
    escalation: Assignment | None
    next_approver_id: str
    status: Literal[
        "specialist_review_required", "pending_approval", "pending_specialist_signoff"
    ]
