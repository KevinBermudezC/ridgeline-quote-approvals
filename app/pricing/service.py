"""Coordinate draft lookup and pricing against a single reporting snapshot."""

from collections.abc import Mapping
from pathlib import Path

from ..database import read_snapshot
from .models import Draft, QuotePricing
from .models.review_limits import ReviewLimits
from .rules import price_quote


class PricingService:
    def __init__(
        self, database: Path, drafts: Mapping[str, Draft], limits: ReviewLimits
    ):
        self.database = database
        self.drafts = drafts
        self.limits = limits

    def preview(self, draft: Draft) -> QuotePricing:
        with read_snapshot(self.database) as db:
            return price_quote(db, draft, limits=self.limits)

    def preview_sample(self, draft_id: str) -> QuotePricing | None:
        draft = self.drafts.get(draft_id)
        return self.preview(draft) if draft is not None else None
