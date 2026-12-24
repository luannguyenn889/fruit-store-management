"""
Module: app.models (Order Service)
Nhiệm vụ: Export đầy đủ 8 ORM models để Alembic (`env.py`) tự động nhận diện vào `Base.metadata`.
"""

from app.models.coupon import Coupon, CouponRedemption
from app.models.loyalty import LoyaltyPointLedger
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
    "LoyaltyPointLedger",
    "Coupon",
    "CouponRedemption",
]
