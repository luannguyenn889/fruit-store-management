"""
Module: app.repositories.payment_repository (Payment Service)
Nhiệm vụ: Thực hiện toàn bộ truy vấn SQLAlchemy 2.0 Async cho `payments`, `refunds`,
          và `payment_events` trong `fruitstore_payment_db`.
"""

import re
from datetime import datetime
from decimal import Decimal
from typing import List, Optional, Tuple
from uuid import UUID

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models.payment import Payment, PaymentEvent, Refund


class PaymentRepository:
    """Lớp truy cập dữ liệu cho giao dịch thanh toán, hoàn tiền và sự kiện."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get_by_id(
        self, payment_id: UUID, for_update: bool = False
    ) -> Optional[Payment]:
        stmt = (
            select(Payment)
            .where(Payment.id == payment_id)
            .options(selectinload(Payment.refunds), selectinload(Payment.events))
        )
        if for_update:
            stmt = stmt.with_for_update()
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_by_idempotency_key(self, idempotency_key: str) -> Optional[Payment]:
        stmt = (
            select(Payment)
            .where(Payment.idempotency_key == idempotency_key)
            .options(selectinload(Payment.refunds), selectinload(Payment.events))
        )
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_succeeded_by_order_id(self, order_id: UUID) -> Optional[Payment]:
        stmt = (
            select(Payment)
            .where(Payment.order_id == order_id, Payment.status == "SUCCEEDED")
            .options(selectinload(Payment.refunds), selectinload(Payment.events))
        )
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_latest_by_order_id(
        self, order_id: UUID, for_update: bool = False
    ) -> Optional[Payment]:
        stmt = (
            select(Payment)
            .where(Payment.order_id == order_id)
            .order_by(Payment.created_at.desc())
            .limit(1)
            .options(selectinload(Payment.refunds), selectinload(Payment.events))
        )
        if for_update:
            stmt = stmt.with_for_update()
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_by_provider_transaction_id(
        self, provider_transaction_id: str, for_update: bool = False
    ) -> Optional[Payment]:
        stmt = (
            select(Payment)
            .where(Payment.provider_transaction_id == provider_transaction_id)
            .options(selectinload(Payment.refunds), selectinload(Payment.events))
        )
        if for_update:
            stmt = stmt.with_for_update()
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def find_pending_by_transfer_text(
        self, text_value: str, for_update: bool = False
    ) -> Optional[Payment]:
        """Tìm giao dịch `PENDING` khớp `order_code` trong nội dung chuyển khoản (bỏ qua ký tự phân cách)."""
        normalized_text = re.sub(r"[^A-Z0-9]", "", text_value.upper())
        if not normalized_text:
            return None

        stmt = (
            select(Payment)
            .where(Payment.status == "PENDING")
            .order_by(Payment.created_at.desc())
            .limit(200)
        )
        result = await self.session.execute(stmt)
        for candidate in result.scalars().all():
            normalized_code = re.sub(r"[^A-Z0-9]", "", candidate.order_code.upper())
            if normalized_code and normalized_code in normalized_text:
                return await self.get_by_id(candidate.id, for_update=for_update)
        return None

    async def get_event_by_provider_event_id(
        self, provider_event_id: str
    ) -> Optional[PaymentEvent]:
        stmt = select(PaymentEvent).where(
            PaymentEvent.provider_event_id == provider_event_id
        )
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def list_events_by_payment_id(
        self, payment_id: UUID
    ) -> List[PaymentEvent]:
        stmt = (
            select(PaymentEvent)
            .where(PaymentEvent.payment_id == payment_id)
            .order_by(PaymentEvent.created_at.asc())
        )
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def get_refund_by_idempotency_key(
        self, idempotency_key: str
    ) -> Optional[Refund]:
        stmt = select(Refund).where(Refund.idempotency_key == idempotency_key)
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_refund_by_id(
        self, refund_id: UUID, for_update: bool = False
    ) -> Optional[Refund]:
        stmt = (
            select(Refund)
            .options(selectinload(Refund.payment))
            .where(Refund.id == refund_id)
        )
        if for_update:
            stmt = stmt.with_for_update()
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def list_refunds(
        self,
        *,
        status: Optional[str] = None,
        page: int = 1,
        limit: int = 20,
    ) -> Tuple[List[Tuple[Refund, Payment]], int]:
        filters = []
        if status:
            filters.append(Refund.status == status.upper().strip())

        count_stmt = select(func.count(Refund.id)).where(*filters)
        total = int((await self.session.execute(count_stmt)).scalar_one())

        stmt = (
            select(Refund, Payment)
            .join(Payment, Payment.id == Refund.payment_id)
            .where(*filters)
            .order_by(Refund.created_at.desc())
            .offset((page - 1) * limit)
            .limit(limit)
        )
        rows = [(r, p) for r, p in (await self.session.execute(stmt)).all()]
        return rows, total

    async def get_total_refunded_amount(self, payment_id: UUID) -> Decimal:
        stmt = select(func.coalesce(func.sum(Refund.amount), 0)).where(
            Refund.payment_id == payment_id,
            Refund.status == "SUCCEEDED",
        )
        result = await self.session.execute(stmt)
        val = result.scalar_one()
        return Decimal(str(val))

    async def add_payment(self, payment: Payment) -> Payment:
        self.session.add(payment)
        await self.session.flush()
        return payment

    async def add_event(self, event: PaymentEvent) -> PaymentEvent:
        self.session.add(event)
        await self.session.flush()
        return event

    async def add_refund(self, refund: Refund) -> Refund:
        self.session.add(refund)
        await self.session.flush()
        return refund

    async def list_payments(
        self,
        *,
        order_id: Optional[UUID] = None,
        status: Optional[str] = None,
        method: Optional[str] = None,
        q: Optional[str] = None,
        from_date: Optional[datetime] = None,
        to_date: Optional[datetime] = None,
        page: int = 1,
        limit: int = 20,
    ) -> Tuple[List[Payment], int]:
        filters = []
        if order_id is not None:
            filters.append(Payment.order_id == order_id)
        if status:
            filters.append(Payment.status == status.upper().strip())
        if method:
            filters.append(Payment.method == method.upper().strip())
        if q:
            pattern = f"%{q.strip()}%"
            filters.append(
                or_(
                    Payment.order_code.ilike(pattern),
                    Payment.idempotency_key.ilike(pattern),
                    Payment.provider_transaction_id.ilike(pattern),
                )
            )
        if from_date is not None:
            filters.append(Payment.created_at >= from_date)
        if to_date is not None:
            filters.append(Payment.created_at <= to_date)

        count_stmt = select(func.count(Payment.id)).where(*filters)
        total = int((await self.session.execute(count_stmt)).scalar_one())

        stmt = (
            select(Payment)
            .where(*filters)
            .order_by(Payment.created_at.desc())
            .offset((page - 1) * limit)
            .limit(limit)
        )
        items = list((await self.session.execute(stmt)).scalars().all())
        return items, total
