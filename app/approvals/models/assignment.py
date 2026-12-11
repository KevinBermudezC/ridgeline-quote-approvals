from pydantic import BaseModel


class Assignment(BaseModel):
    primary_approver_id: str
    approver_id: str
    name: str
    role: str
    backup_chain: list[str]
