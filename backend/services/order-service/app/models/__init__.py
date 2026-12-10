"""
Module: app.models (Order Service)
Nhiệm vụ: Export đầy đủ 5 ORM models để Alembic (`env.py`) tự động nhận diện vào `Base.metadata`.
"""

from app.models.order import (
    Customer,
    CustomerAddress,
    Order,
    OrderItem,
    OrderStatusHistory,
)

__all__ = [
    "Customer",
    "CustomerAddress",
    "Order",
    "OrderItem",
    "OrderStatusHistory",
]
