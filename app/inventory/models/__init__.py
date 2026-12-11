from .stock_reading import StockReading

# None is an explicit not_found. An omitted key means the lookup failed.
StockSnapshot = dict[str, StockReading | None]

__all__ = ["StockReading", "StockSnapshot"]
