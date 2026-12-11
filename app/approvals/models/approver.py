from datetime import date

from pydantic import BaseModel


class Approver(BaseModel):
    approver_id: str
    name: str
    role: str
    region: str
    backup_approver_id: str | None
    out_of_office_from: date | None
    out_of_office_to: date | None

    def is_out(self, today: date) -> bool:
        start, end = self.out_of_office_from, self.out_of_office_to
        if start is None and end is None:
            return False
        return (start or date.min) <= today <= (end or date.max)
