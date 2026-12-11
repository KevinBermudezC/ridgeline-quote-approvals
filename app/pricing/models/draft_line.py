from decimal import Decimal

from pydantic import BaseModel, Field


class DraftLine(BaseModel):
    line: int = Field(gt=0)
    part_number: str = Field(min_length=1)
    quantity: int = Field(gt=0, strict=True)
    unit: str = Field(min_length=1)
    extraction_confidence: Decimal = Field(ge=0, le=1)
