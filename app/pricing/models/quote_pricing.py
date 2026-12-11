from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel

from .priced_line import PricedLine


class QuotePricing(BaseModel):
    draft_id: str
    customer_id: str
    priced_at: datetime
    proposed_discount_pct: Decimal
    lines: list[PricedLine]
    list_total: Decimal
    base_total: Decimal
    unrounded_net_total: Decimal
    net_total: Decimal
    effective_discount_pct: Decimal
    flags: list[str]
