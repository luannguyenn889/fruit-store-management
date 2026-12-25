"""
Module: app.models.reconciliation (Order Service)
Nhiệm vụ: Lưu trữ các hồ sơ đối soát thanh toán đến muộn (`payment_reconciliation_cases`):
          - Ghi nhận idempotent theo `payment_id` (unique).
          - Theo dõi trạng thái khôi phục đơn (`RESTORED`) hoặc chờ hoàn tiền (`REFUND_REQUIRED` -> `REFUNDED`).
          - Dùng `sqlalchemy.JSON` để tương thích cả PostgreSQL lẫn SQLite trong pytest.
"""

from datetime import datetime
from decimal import Decimal
from typing import Any, Dict, Optional
import uuid

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    JSON,
    Numeric,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class PaymentReconciliationCase(Base):
    """Bảng `payment_reconciliation_cases`: Hồ sơ đối soát thanh toán đến muộn."""

    __tablename__ = "payment_reconciliation_cases"
    __table_args__ = (
        CheckConstraint(
            "resolution IN ('RESTORED', 'REFUND_REQUIRED', 'REFUNDED', 'MANUAL_RESOLVED')",
            name="chk_recon_cases_resolution",
        ),
        CheckConstraint(
            "status IN ('OPEN', 'RESOLVED')",
            name="chk_recon_cases_status",
        ),
        CheckConstraint("amount >= 0", name="chk_recon_cases_amount_nonneg"),
        Index("idx_recon_cases_status_created", "status", text("created_at DESC")),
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
    payment_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), unique=True, nullable=False, index=True
    )
    amount: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    method: Mapped[str] = mapped_column(String(30), nullable=False)
    provider_transaction_id: Mapped[Optional[str]] = mapped_column(
        String(150), nullable=True
    )
    case_type: Mapped[str] = mapped_column(
        String(30),
        nullable=False,
        default="LATE_PAYMENT",
        server_default=text("'LATE_PAYMENT'"),
    )
    order_status_at_receipt: Mapped[str] = mapped_column(String(25), nullable=False)
    resolution: Mapped[str] = mapped_column(String(30), nullable=False)
    status: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        default="OPEN",
        server_default=text("'OPEN'"),
    )
    details: Mapped[Optional[Dict[str, Any]]] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    resolved_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    resolved_by_user_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        PG_UUID(as_uuid=True), nullable=True
    )
    resolution_note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
