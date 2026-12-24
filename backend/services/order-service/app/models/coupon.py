"""
Module: app.models.coupon (Order Service)
Nhiệm vụ: Định nghĩa 2 ORM models SQLAlchemy 2.0 Async cho hệ thống Mã khuyến mãi:
          1. `Coupon` (`coupons`): Định nghĩa mã giảm giá (PERCENT, FIXED_AMOUNT,
             FREESHIP, COMBO), điều kiện áp dụng, giới hạn lượt dùng toàn hệ thống
             và theo từng khách hàng, phân hạng áp dụng, kênh và voucher cá nhân/sinh nhật.
          2. `CouponRedemption` (`coupon_redemptions`): Nhật ký giữ lượt (RESERVED),
             chốt dùng (REDEEMED) và hoàn lượt (RELEASED) gắn vòng đời đơn hàng.
          Tuân thủ NFR-K04: Khóa chính UUID, tiền tệ NUMERIC(14,2), không dùng Float.
"""

from datetime import datetime
from decimal import Decimal
from typing import TYPE_CHECKING, List, Optional
import uuid

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    JSON,
    Numeric,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base

if TYPE_CHECKING:
    from app.models.order import Customer, Order


class Coupon(Base):
    """Bảng `coupons`: Quản lý chương trình mã khuyến mãi, voucher theo hạng và voucher sinh nhật."""

    __tablename__ = "coupons"
    __table_args__ = (
        CheckConstraint(
            "discount_type IN ('PERCENT', 'FIXED_AMOUNT', 'FREESHIP', 'COMBO')",
            name="chk_coupons_discount_type",
        ),
        CheckConstraint("discount_value >= 0", name="chk_coupons_discount_value_nonneg"),
        CheckConstraint(
            "max_discount_amount IS NULL OR max_discount_amount >= 0",
            name="chk_coupons_max_discount_nonneg",
        ),
        CheckConstraint(
            "min_order_amount >= 0", name="chk_coupons_min_order_amount_nonneg"
        ),
        CheckConstraint("valid_to > valid_from", name="chk_coupons_valid_range"),
        CheckConstraint(
            "usage_limit IS NULL OR usage_limit > 0",
            name="chk_coupons_usage_limit_pos",
        ),
        CheckConstraint("used_count >= 0", name="chk_coupons_used_count_nonneg"),
        CheckConstraint(
            "usage_limit IS NULL OR used_count <= usage_limit",
            name="chk_coupons_used_lte_limit",
        ),
        CheckConstraint("per_user_limit > 0", name="chk_coupons_per_user_limit_pos"),
        CheckConstraint(
            "channel IN ('ALL', 'POS', 'ONLINE')", name="chk_coupons_channel"
        ),
        CheckConstraint(
            "source_type IN ('MANUAL', 'BIRTHDAY_AUTO', 'TIER_REWARD')",
            name="chk_coupons_source_type",
        ),
        Index("idx_coupons_active_window", "is_active", "valid_from", "valid_to"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    code: Mapped[str] = mapped_column(
        String(50), unique=True, nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    discount_type: Mapped[str] = mapped_column(String(20), nullable=False)
    discount_value: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    max_discount_amount: Mapped[Optional[Decimal]] = mapped_column(
        Numeric(14, 2), nullable=True
    )
    min_order_amount: Mapped[Decimal] = mapped_column(
        Numeric(14, 2),
        nullable=False,
        default=Decimal("0.00"),
        server_default=text("0"),
    )
    valid_from: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    valid_to: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    usage_limit: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    used_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    per_user_limit: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default=text("1")
    )
    eligible_tiers: Mapped[Optional[List[str]]] = mapped_column(JSON, nullable=True)
    applicable_product_ids: Mapped[Optional[List[str]]] = mapped_column(
        JSON, nullable=True
    )
    channel: Mapped[str] = mapped_column(
        String(20), nullable=False, default="ALL", server_default=text("'ALL'")
    )
    target_customer_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("customers.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    source_type: Mapped[str] = mapped_column(
        String(30), nullable=False, default="MANUAL", server_default=text("'MANUAL'")
    )
    auto_grant_key: Mapped[Optional[str]] = mapped_column(
        String(120), unique=True, nullable=True, index=True
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("TRUE")
    )
    created_by_user_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        PG_UUID(as_uuid=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )

    target_customer: Mapped[Optional["Customer"]] = relationship(
        back_populates="personal_coupons"
    )
    redemptions: Mapped[List["CouponRedemption"]] = relationship(
        back_populates="coupon"
    )


class CouponRedemption(Base):
    """Bảng `coupon_redemptions`: Theo dõi trạng thái giữ/chốt/hoàn lượt mã khuyến mãi theo đơn."""

    __tablename__ = "coupon_redemptions"
    __table_args__ = (
        CheckConstraint(
            "status IN ('RESERVED', 'REDEEMED', 'RELEASED')",
            name="chk_coupon_redemptions_status",
        ),
        CheckConstraint(
            "discount_amount >= 0", name="chk_coupon_redemptions_discount_nonneg"
        ),
        Index(
            "idx_coupon_redemptions_coupon_customer_status",
            "coupon_id",
            "customer_id",
            "status",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    coupon_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("coupons.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    order_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("orders.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
        index=True,
    )
    customer_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("customers.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    coupon_code_snapshot: Mapped[str] = mapped_column(String(50), nullable=False)
    discount_amount: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    status: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        default="RESERVED",
        server_default=text("'RESERVED'"),
    )
    reserved_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    redeemed_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    released_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    release_reason: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    coupon: Mapped["Coupon"] = relationship(back_populates="redemptions")
    order: Mapped["Order"] = relationship(back_populates="coupon_redemption")
    customer: Mapped[Optional["Customer"]] = relationship(
        back_populates="coupon_redemptions"
    )
