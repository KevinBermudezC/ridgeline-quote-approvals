from decimal import Decimal

from pydantic import BaseModel, Field

from .draft_line import DraftLine


class Draft(BaseModel):
    draft_id: str
    customer_id: str
    proposed_discount_pct: Decimal = Field(ge=0, le=100)
    lines: list[DraftLine] = Field(min_length=1)
