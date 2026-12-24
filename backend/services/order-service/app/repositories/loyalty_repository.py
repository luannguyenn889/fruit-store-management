"""
Module: app.repositories.loyalty_repository (Order Service)
Nhiệm vụ: Tầng truy xuất SQLAlchemy 2.0 Async cho sổ cái điểm (`loyalty_point_ledger`),
          tính tổng chi tiêu 12 tháng từ `orders`, khóa dòng `customers` và truy vấn
          phục vụ các tác vụ tri ân sinh nhật / bảo lưu hạng / hết hạn điểm.
"""

from datetime import datetime
from decimal import Decimal
from typing import List, Optional, Tuple
from uuid import UUID

from sqlalchemy import and_, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.loyalty import LoyaltyPointLedger
from app.models.order import Customer, Order


class LoyaltyRepository:
    """Repository thao tác dữ liệu Loyalty & VIP trong `fruitstore_order_db`."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    def _supports_row_lock(self) -> bool:
        """Kiểm tra dialect hiện tại có hỗ trợ `SELECT ... FOR UPDATE` hay không."""
        bind = self.session.bind
        dialect_name = bind.dialect.name if bind is not None else ""
        return "sqlite" not in dialect_name.lower()

    async def get_customer(
        self, customer_id: UUID, *, for_update: bool = False
    ) -> Optional[Customer]:
        """Lấy bản ghi khách hàng, hỗ trợ khóa dòng khi cập nhật điểm/hạng."""
        stmt = (
            select(Customer)
            .execution_options(populate_existing=True)
            .where(Customer.id == customer_id)
        )
        if for_update and self._supports_row_lock():
            stmt = stmt.with_for_update()
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_customer_by_user_id(
        self, user_id: UUID, *, for_update: bool = False
    ) -> Optional[Customer]:
        """Lấy hồ sơ khách hàng theo `user_id` của Auth Service."""
        stmt = (
            select(Customer)
            .execution_options(populate_existing=True)
            .where(Customer.user_id == user_id)
        )
        if for_update and self._supports_row_lock():
            stmt = stmt.with_for_update()
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_ledger_by_idempotency_key(
        self, idempotency_key: str
    ) -> Optional[LoyaltyPointLedger]:
        """Kiểm tra khóa chống trùng sổ cái điểm."""
        stmt = select(LoyaltyPointLedger).where(
            LoyaltyPointLedger.idempotency_key == idempotency_key
        )
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_earn_entry_for_order(
        self, order_id: UUID
    ) -> Optional[LoyaltyPointLedger]:
        """Tìm dòng cộng điểm `EARN` tương ứng với một đơn hàng."""
        stmt = select(LoyaltyPointLedger).where(
            and_(
                LoyaltyPointLedger.order_id == order_id,
                LoyaltyPointLedger.entry_type == "EARN",
            )
        )
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def list_ledger_entries(
        self,
        customer_id: UUID,
        *,
        entry_type: Optional[str] = None,
        page: int = 1,
        limit: int = 20,
    ) -> Tuple[List[LoyaltyPointLedger], int]:
        """Lấy lịch sử sổ cái điểm của một khách hàng có lọc theo loại và phân trang."""
        filters = [LoyaltyPointLedger.customer_id == customer_id]
        if entry_type:
            filters.append(LoyaltyPointLedger.entry_type == entry_type.upper())

        count_stmt = select(func.count(LoyaltyPointLedger.id)).where(and_(*filters))
        total = int((await self.session.execute(count_stmt)).scalar_one())

        offset = max(0, (page - 1) * limit)
        stmt = (
            select(LoyaltyPointLedger)
            .where(and_(*filters))
            .order_by(LoyaltyPointLedger.created_at.desc(), LoyaltyPointLedger.id.desc())
            .offset(offset)
            .limit(limit)
        )
        result = await self.session.execute(stmt)
        return list(result.scalars().all()), total

    async def list_positive_remaining_entries_fifo(
        self, customer_id: UUID, *, only_expired_before: Optional[datetime] = None
    ) -> List[LoyaltyPointLedger]:
        """
        Lấy danh sách các dòng cộng điểm (`EARN`, `BONUS`) còn `remaining_points > 0`
        theo thứ tự FIFO (sắp hết hạn trước / tạo trước) để tiêu điểm hoặc hết hạn chính xác.
        """
        filters = [
            LoyaltyPointLedger.customer_id == customer_id,
            LoyaltyPointLedger.entry_type.in_(("EARN", "BONUS")),
            LoyaltyPointLedger.remaining_points.is_not(None),
            LoyaltyPointLedger.remaining_points > 0,
        ]
        if only_expired_before is not None:
            filters.append(LoyaltyPointLedger.expires_at.is_not(None))
            filters.append(LoyaltyPointLedger.expires_at <= only_expired_before)

        stmt = (
            select(LoyaltyPointLedger)
            .where(and_(*filters))
            .order_by(
                LoyaltyPointLedger.expires_at.asc(),
                LoyaltyPointLedger.created_at.asc(),
            )
        )
        if self._supports_row_lock():
            stmt = stmt.with_for_update()
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def calculate_customer_spent_since(
        self, customer_id: UUID, since_dt: datetime
    ) -> Decimal:
        """
        Tính tổng chi tiêu thực tế của khách hàng trong cửa sổ thời gian (6-12 tháng):
        chỉ tính đơn `payment_status = 'PAID'` và không bị hủy/hết hạn (`CANCELLED`/`EXPIRED`).
        """
        stmt = select(func.coalesce(func.sum(Order.total_amount), Decimal("0.00"))).where(
            and_(
                Order.customer_id == customer_id,
                Order.payment_status == "PAID",
                Order.status.notin_(("CANCELLED", "EXPIRED")),
                Order.created_at >= since_dt,
            )
        )
        raw = (await self.session.execute(stmt)).scalar_one()
        return Decimal(str(raw or "0.00"))

    async def list_loyalty_members_with_birthday(self) -> List[Customer]:
        """Lấy toàn bộ thành viên thân thiết đã đăng ký có khai báo ngày sinh."""
        stmt = (
            select(Customer)
            .where(
                and_(
                    Customer.is_loyalty_member.is_(True),
                    Customer.date_of_birth.is_not(None),
                )
            )
            .order_by(Customer.created_at.asc())
        )
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def list_loyalty_members_for_tier_evaluation(self) -> List[Customer]:
        """Lấy toàn bộ thành viên thân thiết để kiểm tra nâng/bảo lưu/hạ hạng định kỳ."""
        stmt = (
            select(Customer)
            .where(Customer.is_loyalty_member.is_(True))
            .order_by(Customer.created_at.asc())
        )
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def list_customer_ids_with_expired_points(
        self, now: datetime
    ) -> List[UUID]:
        """Tìm danh sách `customer_id` đang có điểm `EARN`/`BONUS` đã quá hạn `expires_at <= now`."""
        stmt = (
            select(LoyaltyPointLedger.customer_id)
            .distinct()
            .where(
                and_(
                    LoyaltyPointLedger.entry_type.in_(("EARN", "BONUS")),
                    LoyaltyPointLedger.remaining_points.is_not(None),
                    LoyaltyPointLedger.remaining_points > 0,
                    LoyaltyPointLedger.expires_at.is_not(None),
                    LoyaltyPointLedger.expires_at <= now,
                )
            )
        )
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    def add_ledger_entry(self, entry: LoyaltyPointLedger) -> None:
        """Thêm một bản ghi sổ cái điểm mới vào session."""
        self.session.add(entry)
