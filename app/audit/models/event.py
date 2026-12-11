from datetime import datetime

from pydantic import BaseModel


class AuditEvent(BaseModel):
    id: int
    timestamp: datetime
    draft_id: str
    action: str
    actor_id: str
    previous_status: str | None
    new_status: str
    previous_approver_id: str | None
    new_approver_id: str | None
    reason: str | None
