"""Re-export the inventory model for existing approval integrations."""

from app.inventory.models import StockReading

__all__ = ["StockReading"]
