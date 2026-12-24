"""
Module: app.models.order (Order Service)
Nhiệm vụ: Định nghĩa 5 ORM models SQLAlchemy 2.0 Async cho `fruitstore_order_db`:
          1. `Customer` (`customers`): Hồ sơ khách hàng, điểm tích lũy và tham chiếu logic Auth DB (FR-D04).
          2. `CustomerAddress` (`customer_addresses`): Sổ địa chỉ giao hàng của khách hàng (FR-D04).
          3. `Order` (`orders`): Đơn hàng kênh POS / ONLINE, khóa chống trùng `idempotency_key` (FR-D01..D09).
          4. `OrderItem` (`order_items`): Chi tiết dòng trái cây kèm snapshot giá/SKU/đơn vị (FR-D01, FR-D06).
          5. `OrderStatusHistory` (`order_status_history`): Nhật ký chuyển trạng thái đơn hàng (FR-D07, FR-D11).
          Tuân thủ NFR-K04: Khóa chính `UUID`, tiền tệ `NUMERIC(14,2)`, khối lượng `NUMERIC(10,3)`.
"""

from datetime import date, datetime
from decimal import Decimal
from typing import TYPE_CHECKING, List, Optional
import uuid

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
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
    from app.models.coupon import Coupon, CouponRedemption
    from app.models.loyalty import LoyaltyPointLedger


class Customer(Base):
    """Bảng `customers`: Hồ sơ khách hàng mua hàng tại POS hoặc Online."""

    __tablename__ = "customers"
    __table_args__ = (
        CheckConstraint("loyalty_points >= 0", name="chk_customers_loyalty_points_nonneg"),
        CheckConstraint(
            "tier IN ('STANDARD', 'SILVER', 'GOLD', 'VIP')",
            name="chk_customers_tier",
        ),
        CheckConstraint(
            "total_spent_12m >= 0", name="chk_customers_total_spent_12m_nonneg"
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    user_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        PG_UUID(as_uuid=True), unique=True, nullable=True, index=True
    )
    full_name: Mapped[str] = mapped_column(String(150), nullable=False)
    phone: Mapped[Optional[str]] = mapped_column(
        String(20), unique=True, nullable=True, index=True
    )
    email: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    is_loyalty_member: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("FALSE"), index=True
    )
    loyalty_enrolled_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    tier: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        default="STANDARD",
        server_default=text("'STANDARD'"),
        index=True,
    )
    total_spent_12m: Mapped[Decimal] = mapped_column(
        Numeric(14, 2),
        nullable=False,
        default=Decimal("0.00"),
        server_default=text("0"),
    )
    date_of_birth: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    tier_updated_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    tier_expires_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    loyalty_points: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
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

    addresses: Mapped[List["CustomerAddress"]] = relationship(
        back_populates="customer", cascade="all, delete-orphan"
    )
    orders: Mapped[List["Order"]] = relationship(back_populates="customer")
    loyalty_ledger: Mapped[List["LoyaltyPointLedger"]] = relationship(
        back_populates="customer", cascade="all, delete-orphan"
    )
    coupon_redemptions: Mapped[List["CouponRedemption"]] = relationship(
        back_populates="customer"
    )
    personal_coupons: Mapped[List["Coupon"]] = relationship(
        back_populates="target_customer", cascade="all, delete-orphan"
    )


class CustomerAddress(Base):
    """Bảng `customer_addresses`: Sổ địa chỉ giao hàng của khách hàng."""

    __tablename__ = "customer_addresses"

    id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    customer_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("customers.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    recipient_name: Mapped[str] = mapped_column(String(150), nullable=False)
    recipient_phone: Mapped[str] = mapped_column(String(20), nullable=False)
    address_line: Mapped[str] = mapped_column(Text, nullable=False)
    ward: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    district: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    city: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    is_default: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("FALSE")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    customer: Mapped["Customer"] = relationship(back_populates="addresses")


class Order(Base):
    """Bảng `orders`: Đơn hàng bán tại quầy (POS) và đặt trực tuyến (ONLINE)."""

    __tablename__ = "orders"
    __table_args__ = (
        CheckConstraint("channel IN ('POS', 'ONLINE')", name="chk_orders_channel"),
        CheckConstraint(
            "status IN ('PENDING_PAYMENT', 'PAID', 'PROCESSING', 'SHIPPING', 'COMPLETED', 'CANCELLED', 'EXPIRED')",
            name="chk_orders_status",
        ),
        CheckConstraint(
            "payment_status IN ('UNPAID', 'PAID', 'FAILED', 'REFUNDED')",
            name="chk_orders_payment_status",
        ),
        CheckConstraint("subtotal >= 0", name="chk_orders_subtotal_nonneg"),
        CheckConstraint("discount_amount >= 0", name="chk_orders_discount_nonneg"),
        CheckConstraint(
            "coupon_discount_amount >= 0", name="chk_orders_coupon_discount_nonneg"
        ),
        CheckConstraint(
            "tier_discount_amount >= 0", name="chk_orders_tier_discount_nonneg"
        ),
        CheckConstraint(
            "points_redeemed >= 0", name="chk_orders_points_redeemed_nonneg"
        ),
        CheckConstraint(
            "points_discount_amount >= 0", name="chk_orders_points_discount_nonneg"
        ),
        CheckConstraint(
            "points_earned >= 0", name="chk_orders_points_earned_nonneg"
        ),
        CheckConstraint("shipping_fee >= 0", name="chk_orders_shipping_fee_nonneg"),
        CheckConstraint("total_amount >= 0", name="chk_orders_total_amount_nonneg"),
        Index("idx_orders_customer_created", "customer_id", text("created_at DESC")),
        Index("idx_orders_status_created", "status", text("created_at DESC")),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    order_code: Mapped[str] = mapped_column(
        String(40), unique=True, nullable=False, index=True
    )
    customer_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("customers.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    channel: Mapped[str] = mapped_column(
        String(20), nullable=False, default="ONLINE", server_default=text("'ONLINE'")
    )
    status: Mapped[str] = mapped_column(
        String(25),
        nullable=False,
        default="PENDING_PAYMENT",
        server_default=text("'PENDING_PAYMENT'"),
        index=True,
    )
    payment_status: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        default="UNPAID",
        server_default=text("'UNPAID'"),
    )
    subtotal: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    discount_amount: Mapped[Decimal] = mapped_column(
        Numeric(14, 2),
        nullable=False,
        default=Decimal("0.00"),
        server_default=text("0"),
    )
    coupon_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("coupons.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    coupon_code_snapshot: Mapped[Optional[str]] = mapped_column(
        String(50), nullable=True
    )
    coupon_discount_amount: Mapped[Decimal] = mapped_column(
        Numeric(14, 2),
        nullable=False,
        default=Decimal("0.00"),
        server_default=text("0"),
    )
    tier_discount_amount: Mapped[Decimal] = mapped_column(
        Numeric(14, 2),
        nullable=False,
        default=Decimal("0.00"),
        server_default=text("0"),
    )
    points_redeemed: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    points_discount_amount: Mapped[Decimal] = mapped_column(
        Numeric(14, 2),
        nullable=False,
        default=Decimal("0.00"),
        server_default=text("0"),
    )
    points_earned: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    shipping_fee: Mapped[Decimal] = mapped_column(
        Numeric(14, 2),
        nullable=False,
        default=Decimal("0.00"),
        server_default=text("0"),
    )
    total_amount: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    shipping_address_snapshot: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    idempotency_key: Mapped[str] = mapped_column(
        String(100), unique=True, nullable=False, index=True
    )
    reservation_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        PG_UUID(as_uuid=True), nullable=True, index=True
    )
    created_by_staff_id: Mapped[Optional[uuid.UUID]] = mapped_column(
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

    customer: Mapped[Optional["Customer"]] = relationship(back_populates="orders")
    items: Mapped[List["OrderItem"]] = relationship(
        back_populates="order", cascade="all, delete-orphan"
    )
    status_history: Mapped[List["OrderStatusHistory"]] = relationship(
        back_populates="order", cascade="all, delete-orphan"
    )
    coupon_redemption: Mapped[Optional["CouponRedemption"]] = relationship(
        back_populates="order", uselist=False, cascade="all, delete-orphan"
    )


class OrderItem(Base):
    """Bảng `order_items`: Chi tiết từng mặt hàng trái cây kèm snapshot giá & đơn vị tại thời điểm mua."""

    __tablename__ = "order_items"
    __table_args__ = (
        CheckConstraint("quantity > 0", name="chk_order_items_quantity_pos"),
        CheckConstraint(
            "unit_price_snapshot >= 0", name="chk_order_items_unit_price_nonneg"
        ),
        CheckConstraint("line_total >= 0", name="chk_order_items_line_total_nonneg"),
        Index("idx_order_items_product", "product_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    order_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("orders.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    product_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), nullable=False
    )
    product_sku_snapshot: Mapped[str] = mapped_column(String(50), nullable=False)
    product_name_snapshot: Mapped[str] = mapped_column(String(200), nullable=False)
    unit_snapshot: Mapped[str] = mapped_column(
        String(20), nullable=False, default="kg", server_default=text("'kg'")
    )
    quantity: Mapped[Decimal] = mapped_column(Numeric(10, 3), nullable=False)
    unit_price_snapshot: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    line_total: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)

    order: Mapped["Order"] = relationship(back_populates="items")


class OrderStatusHistory(Base):
    """Bảng `order_status_history`: Lịch sử mọi lần chuyển trạng thái đơn hàng."""

    __tablename__ = "order_status_history"

    id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    order_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("orders.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    old_status: Mapped[Optional[str]] = mapped_column(String(25), nullable=True)
    new_status: Mapped[str] = mapped_column(String(25), nullable=False)
    note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    changed_by_user_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        PG_UUID(as_uuid=True), nullable=True
    )
    changed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    order: Mapped["Order"] = relationship(back_populates="status_history")
