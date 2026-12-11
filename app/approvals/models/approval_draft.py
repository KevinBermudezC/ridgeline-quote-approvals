from pydantic import AwareDatetime, Field

from app.pricing.models import Draft


class ApprovalDraft(Draft):
    draft_id: str = Field(min_length=1)
    rfq_id: str = Field(min_length=1)
    created_at: AwareDatetime
    prepared_by: str = Field(min_length=1)
