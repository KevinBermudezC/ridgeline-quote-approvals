from typing import Literal

from pydantic import BaseModel


class Duplicate(BaseModel):
    draft_id: str
    status: Literal["duplicate"] = "duplicate"
    duplicate_of: str
    next_approver_id: None = None
