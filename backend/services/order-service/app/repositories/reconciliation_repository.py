"""
Module: app.repositories.reconciliation_repository (Order Service)
Nhiệm vụ: Truy xuất SQLAlchemy 2.0 Async cho bảng `payment_reconciliation_cases`.
"""

from typing import Dict, List, Optional, Tuple
from uuid import UUID

from sqlalchemy import and_, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.order import Order
from app.models.reconciliation import PaymentReconciliationCase


class ReconciliationRepository:
    """Repository quản lý hồ sơ đối soát thanh toán đến muộn."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get_by_id(
        self, case_id: UUID
    ) -> Optional[PaymentReconciliationCase]:
        result = await self.session.execute(
            select(PaymentReconciliationCase).where(
                PaymentReconciliationCase.id == case_id
            )
        )
        return result.scalar_one_or_none()

    async def get_by_payment_id(
        self, payment_id: UUID
    ) -> Optional[PaymentReconciliationCase]:
        result = await self.session.execute(
            select(PaymentReconciliationCase).where(
                PaymentReconciliationCase.payment_id == payment_id
            )
        )
        return result.scalar_one_or_none()

    async def get_latest_by_order_id(
        self, order_id: UUID
    ) -> Optional[PaymentReconciliationCase]:
        result = await self.session.execute(
            select(PaymentReconciliationCase)
            .where(PaymentReconciliationCase.order_id == order_id)
            .order_by(PaymentReconciliationCase.created_at.desc())
            .limit(1)
        )
        return result.scalar_one_or_none()

    async def get_latest_by_order_ids(
        self, order_ids: List[UUID]
    ) -> Dict[UUID, PaymentReconciliationCase]:
        if not order_ids:
            return {}
        result = await self.session.execute(
            select(PaymentReconciliationCase)
            .where(PaymentReconciliationCase.order_id.in_(order_ids))
            .order_by(PaymentReconciliationCase.created_at.desc())
        )
        latest: Dict[UUID, PaymentReconciliationCase] = {}
        for case in result.scalars().all():
            latest.setdefault(case.order_id, case)
        return latest

    async def get_open_by_order_id(
        self, order_id: UUID, payment_id: Optional[UUID] = None
    ) -> Optional[PaymentReconciliationCase]:
        filters = [
            PaymentReconciliationCase.order_id == order_id,
            PaymentReconciliationCase.status == "OPEN",
        ]
        if payment_id is not None:
            filters.append(PaymentReconciliationCase.payment_id == payment_id)
        result = await self.session.execute(
            select(PaymentReconciliationCase)
            .where(and_(*filters))
            .order_by(PaymentReconciliationCase.created_at.desc())
            .limit(1)
        )
        return result.scalar_one_or_none()

    async def list_cases(
        self,
        *,
        status: Optional[str] = None,
        resolution: Optional[str] = None,
        page: int = 1,
        limit: int = 20,
    ) -> Tuple[List[Tuple[PaymentReconciliationCase, str]], int]:
        filters = []
        if status:
            filters.append(PaymentReconciliationCase.status == status.upper())
        if resolution:
            filters.append(PaymentReconciliationCase.resolution == resolution.upper())

        count_stmt = select(func.count(PaymentReconciliationCase.id))
        if filters:
            count_stmt = count_stmt.where(and_(*filters))
        total = int((await self.session.execute(count_stmt)).scalar_one())

        offset = max(0, (page - 1) * limit)
        stmt = (
            select(PaymentReconciliationCase, Order.order_code)
            .join(Order, Order.id == PaymentReconciliationCase.order_id)
            .order_by(PaymentReconciliationCase.created_at.desc())
            .offset(offset)
            .limit(limit)
        )
        if filters:
            stmt = stmt.where(and_(*filters))
        result = await self.session.execute(stmt)
        rows = [(case, code) for case, code in result.all()]
        return rows, total

    def add_case(self, case: PaymentReconciliationCase) -> None:
        self.session.add(case)
