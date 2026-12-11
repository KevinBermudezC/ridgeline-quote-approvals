from pydantic import BaseModel


class ReviewFlag(BaseModel):
    code: str
    line: int | None = None
    part_number: str | None = None
