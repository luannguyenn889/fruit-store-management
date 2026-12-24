"""
Module: app.models (Order Service)
Nhiệm vụ: Export đầy đủ 11 ORM models để Alembic (`env.py`) tự động nhận diện vào `Base.metadata`.
"""

from app.models.coupon import Coupon, CouponRedemption
from app.models.loyalty import LoyaltyPointLedger
from app.models.notification import Notification, NotificationOutbox
from app.models.order import (
    Customer,
    CustomerAddress,
    Order,
    OrderItem,
    OrderStatusHistory,
)
from app.models.order_limit import OrderLimitSettings

__all__ = [
    "Customer",
    "CustomerAddress",
    "Order",
    "OrderItem",
    "OrderStatusHistory",
    "LoyaltyPointLedger",
    "Coupon",
    "CouponRedemption",
    "NotificationOutbox",
    "Notification",
    "OrderLimitSettings",
]
