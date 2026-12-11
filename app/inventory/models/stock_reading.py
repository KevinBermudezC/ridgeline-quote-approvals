from typing import Annotated

from pydantic import AwareDatetime, BaseModel, Field


class StockReading(BaseModel):
    part_number: str
    warehouses: dict[str, Annotated[int, Field(ge=0, strict=True)]] = Field(
        min_length=1
    )
    as_of: AwareDatetime
