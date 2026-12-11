"""
Module: app.models.payment (Payment Service)
Nhiệm vụ: Định nghĩa 3 model SQLAlchemy 2.0 Async cho `fruitstore_payment_db`:
          - `Payment` (`payments`): Giao dịch thanh toán (CASH, BANK_QR, VNPAY_MOCK, MOMO_MOCK).
          - `Refund` (`refunds`): Giao dịch hoàn tiền gắn với `Payment`.
          - `PaymentEvent` (`payment_events`): Nhật ký sự kiện & webhook callback idempotent.
          Tuân thủ NFR-K04: PK là UUID, tiền tệ dùng NUMERIC(14, 2), tuyệt đối không dùng FLOAT.
"""

from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Dict, List, Optional
from uuid import UUID, uuid4

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    JSON,
    Numeric,
    String,
    Text,
    Uuid,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


class Payment(Base):
    """Bảng `payments`: Giao dịch thanh toán cho từng đơn hàng."""

    __tablename__ = "payments"
    __table_args__ = (
        CheckConstraint("amount > 0", name="ck_payments_amount_positive"),
        CheckConstraint(
            "method IN ('CASH', 'BANK_QR', 'VNPAY_MOCK', 'MOMO_MOCK')",
            name="ck_payments_method_valid",
        ),
        CheckConstraint(
            "status IN ('PENDING', 'SUCCEEDED', 'FAILED', 'REFUNDED')",
            name="ck_payments_status_valid",
        ),
        Index(
            "uq_payments_order_succeeded",
            "order_id",
            unique=True,
            postgresql_where=text("status = 'SUCCEEDED'"),
            sqlite_where=text("status = 'SUCCEEDED'"),
        ),
        Index("idx_payments_order_id", "order_id"),
        Index("idx_payments_status_created", "status", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    order_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    order_code: Mapped[str] = mapped_column(String(40), nullable=False)
    amount: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    method: Mapped[str] = mapped_column(String(30), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="PENDING")
    idempotency_key: Mapped[str] = mapped_column(
        String(100), nullable=False, unique=True
    )
    provider_transaction_id: Mapped[Optional[str]] = mapped_column(
        String(150), nullable=True, unique=True
    )
    paid_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utc_now
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utc_now, onupdate=_utc_now
    )

    refunds: Mapped[List["Refund"]] = relationship(
        "Refund",
        back_populates="payment",
        order_by="Refund.created_at.desc()",
        lazy="selectin",
    )
    events: Mapped[List["PaymentEvent"]] = relationship(
        "PaymentEvent",
        back_populates="payment",
        order_by="PaymentEvent.created_at.asc()",
        cascade="all, delete-orphan",
        lazy="selectin",
    )


class Refund(Base):
    """Bảng `refunds`: Lịch sử hoàn tiền cho giao dịch thanh toán thành công."""

    __tablename__ = "refunds"
    __table_args__ = (
        CheckConstraint("amount > 0", name="ck_refunds_amount_positive"),
        CheckConstraint(
            "status IN ('PENDING', 'SUCCEEDED', 'FAILED')",
            name="ck_refunds_status_valid",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    payment_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("payments.id", ondelete="RESTRICT"),
        nullable=False,
    )
    amount: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="PENDING")
    idempotency_key: Mapped[str] = mapped_column(
        String(100), nullable=False, unique=True
    )
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    requested_by_user_id: Mapped[Optional[UUID]] = mapped_column(
        Uuid(as_uuid=True), nullable=True
    )
    refunded_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utc_now
    )

    payment: Mapped["Payment"] = relationship("Payment", back_populates="refunds")


class PaymentEvent(Base):
    """Bảng `payment_events`: Nhật ký sự kiện & webhook callback (chống xử lý lặp)."""

    __tablename__ = "payment_events"

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    payment_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("payments.id", ondelete="CASCADE"),
        nullable=False,
    )
    event_type: Mapped[str] = mapped_column(String(50), nullable=False)
    provider_event_id: Mapped[Optional[str]] = mapped_column(
        String(150), nullable=True, unique=True
    )
    raw_payload: Mapped[Optional[Dict[str, Any]]] = mapped_column(
        JSON().with_variant(JSONB(), "postgresql"),
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utc_now
    )

    payment: Mapped["Payment"] = relationship("Payment", back_populates="events")
