"""
Module: app.models.order_limit (Order Service)
Nhiệm vụ: Định nghĩa ORM model singleton `OrderLimitSettings` (`order_limit_settings`)
          lưu cấu hình giới hạn đơn hàng do Manager/Admin chỉnh sửa trực tiếp qua UI.
"""

from datetime import datetime
from decimal import Decimal
from typing import List, Optional
import uuid

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    Integer,
    JSON,
    Numeric,
    SmallInteger,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base

DEFAULT_VIP_TIERS: List[str] = ["GOLD", "VIP"]


def default_vip_tiers() -> List[str]:
    return list(DEFAULT_VIP_TIERS)


class OrderLimitSettings(Base):
    """Bảng singleton `order_limit_settings` (chỉ có 1 dòng `id = 1`)."""

    __tablename__ = "order_limit_settings"
    __table_args__ = (
        CheckConstraint("id = 1", name="chk_order_limit_settings_singleton"),
        CheckConstraint(
            "online_max_amount > 0", name="chk_order_limit_online_max_pos"
        ),
        CheckConstraint(
            "online_vip_max_amount > 0", name="chk_order_limit_online_vip_max_pos"
        ),
        CheckConstraint("pos_max_amount > 0", name="chk_order_limit_pos_max_pos"),
        CheckConstraint("max_line_items >= 1", name="chk_order_limit_max_items_pos"),
        CheckConstraint(
            "online_max_weight_kg > 0", name="chk_order_limit_max_weight_pos"
        ),
        CheckConstraint(
            "max_pending_orders_per_customer >= 1",
            name="chk_order_limit_max_pending_pos",
        ),
    )

    id: Mapped[int] = mapped_column(SmallInteger, primary_key=True, default=1)
    online_max_amount: Mapped[Decimal] = mapped_column(
        Numeric(14, 2),
        nullable=False,
        default=Decimal("10000000.00"),
        server_default=text("10000000.00"),
    )
    online_vip_max_amount: Mapped[Decimal] = mapped_column(
        Numeric(14, 2),
        nullable=False,
        default=Decimal("30000000.00"),
        server_default=text("30000000.00"),
    )
    vip_tiers: Mapped[List[str]] = mapped_column(
        JSON,
        nullable=False,
        default=default_vip_tiers,
    )
    pos_max_amount: Mapped[Decimal] = mapped_column(
        Numeric(14, 2),
        nullable=False,
        default=Decimal("50000000.00"),
        server_default=text("50000000.00"),
    )
    max_line_items: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=30,
        server_default=text("30"),
    )
    online_max_weight_kg: Mapped[Decimal] = mapped_column(
        Numeric(10, 3),
        nullable=False,
        default=Decimal("50.000"),
        server_default=text("50.000"),
    )
    max_pending_orders_per_customer: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=2,
        server_default=text("2"),
    )
    updated_by_user_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        PG_UUID(as_uuid=True), nullable=True
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )
