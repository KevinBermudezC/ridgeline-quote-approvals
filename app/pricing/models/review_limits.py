from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field


class ReviewLimits(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    min_extraction_confidence: Decimal = Field(ge=0, le=1)
    max_export_age_hours: int = Field(gt=0, strict=True)
