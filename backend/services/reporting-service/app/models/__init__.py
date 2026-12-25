"""
Module: app.models (Reporting Service)
Nhiệm vụ: Export đầy đủ 5 ORM models Read-Model để Alembic (`env.py`) tự động nhận diện vào `Base.metadata`.
"""

from app.models.reporting import (
    DailySalesSummary,
    InboundSummary,
    InventorySnapshot,
    ProductDim,
    ProductSalesSummary,
    SyncCheckpoint,
    WastageSummary,
)

__all__ = [
    "DailySalesSummary",
    "ProductSalesSummary",
    "WastageSummary",
    "InventorySnapshot",
    "SyncCheckpoint",
    "ProductDim",
    "InboundSummary",
]
