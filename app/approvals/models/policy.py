import json
from decimal import Decimal
from pathlib import Path
from typing import Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.pricing.models.review_limits import ReviewLimits

POLICY_FILE = Path(__file__).resolve().parents[1] / "policy.json"


class ApprovalPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    manager_discount_above_pct: Decimal = Field(ge=0, le=100)
    manager_net_at_least: Decimal = Field(gt=0)
    vp_discount_above_pct: Decimal = Field(ge=0, le=100)
    pricing_review: ReviewLimits
    max_stock_age_hours: int = Field(gt=0, strict=True)
    duplicate_window_hours: int = Field(gt=0, strict=True)

    @model_validator(mode="after")
    def check_threshold_order(self) -> Self:
        if self.vp_discount_above_pct <= self.manager_discount_above_pct:
            raise ValueError("VP discount threshold must exceed the manager threshold")
        return self

    @classmethod
    def load(cls, path: Path = POLICY_FILE) -> Self:
        return cls.model_validate(
            json.loads(path.read_text(encoding="utf-8"), parse_float=Decimal)
        )
