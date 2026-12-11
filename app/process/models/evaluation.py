from pydantic import BaseModel

from app.approvals.models.approval_draft import ApprovalDraft
from app.approvals.service import Decision
from app.inventory import StockSnapshot
from app.pricing.models import QuotePricing


class Evaluation(BaseModel):
    """The inputs and results of one draft evaluation at processing time."""

    draft: ApprovalDraft
    pricing: QuotePricing | None
    inventory: StockSnapshot
    initial_routing: Decision
