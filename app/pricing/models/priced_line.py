from decimal import Decimal
from typing import Literal

from .draft_line import DraftLine


class PricedLine(DraftLine):
    list_price: Decimal
    unit_price: Decimal
    price_source: Literal["contract", "list"]
    unrounded_net_total: Decimal
    flags: list[str]
