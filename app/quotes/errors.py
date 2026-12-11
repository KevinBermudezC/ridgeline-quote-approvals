from typing import Literal


class QuoteError(Exception):
    def __init__(self, kind: Literal["missing", "forbidden", "conflict"], message: str):
        super().__init__(message)
        self.kind = kind
