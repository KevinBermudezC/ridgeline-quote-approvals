from datetime import datetime
from typing import Literal

from pydantic import BaseModel

Action = Literal["approve", "reject"]


class DecisionRecord(BaseModel):
    action: Action
    actor_id: str
    reason: str | None
    decided_at: datetime
    from_status: str
    to_status: str
    next_approver_id: str | None
