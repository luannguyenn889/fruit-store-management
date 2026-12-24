"""
Module: app.models.loyalty (Order Service)
Nhiệm vụ: Định nghĩa ORM model `LoyaltyPointLedger` (`loyalty_point_ledger`) lưu sổ cái
          biến động điểm tích lũy khách hàng thân thiết (EARN, REDEEM, BONUS, EXPIRE,
          REFUND_CLAWBACK) kèm khóa chống trùng `idempotency_key` và theo dõi điểm còn
          hiệu lực theo FIFO (`remaining_points`, `expires_at`).
          Tuân thủ NFR-K04: Khóa chính UUID, không sử dụng Float.
"""

from datetime import datetime
from typing import TYPE_CHECKING, Optional
import uuid

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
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


class LoyaltyPointLedger(Base):
    """Bảng `loyalty_point_ledger`: Sổ cái ghi nhận mọi giao dịch cộng/trừ điểm tích lũy."""

    __tablename__ = "loyalty_point_ledger"
    __table_args__ = (
        CheckConstraint(
            "entry_type IN ('EARN', 'REDEEM', 'BONUS', 'EXPIRE', 'REFUND_CLAWBACK')",
            name="chk_loyalty_ledger_entry_type",
        ),
        CheckConstraint("points_delta != 0", name="chk_loyalty_ledger_delta_nonzero"),
        CheckConstraint("balance_after >= 0", name="chk_loyalty_ledger_balance_nonneg"),
        CheckConstraint(
            "remaining_points IS NULL OR remaining_points >= 0",
            name="chk_loyalty_ledger_remaining_nonneg",
        ),
        Index(
            "idx_loyalty_ledger_customer_created",
            "customer_id",
            text("created_at DESC"),
        ),
        Index("idx_loyalty_ledger_expires_at", "expires_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    customer_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("customers.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    order_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("orders.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    entry_type: Mapped[str] = mapped_column(String(25), nullable=False)
    points_delta: Mapped[int] = mapped_column(Integer, nullable=False)
    remaining_points: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    balance_after: Mapped[int] = mapped_column(Integer, nullable=False)
    idempotency_key: Mapped[str] = mapped_column(
        String(120), unique=True, nullable=False, index=True
    )
    expires_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_by_user_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        PG_UUID(as_uuid=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    customer: Mapped["Customer"] = relationship(back_populates="loyalty_ledger")
    order: Mapped[Optional["Order"]] = relationship()
