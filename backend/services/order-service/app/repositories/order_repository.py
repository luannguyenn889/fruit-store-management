"""
Module: app.repositories.order_repository (Order Service)
Nhiệm vụ: Tầng truy xuất cơ sở dữ liệu (`fruitstore_order_db`) cho Khách hàng
          (`customers`, `customer_addresses`), Đơn hàng (`orders`, `order_items`)
          và Lịch sử trạng thái (`order_status_history`).
          Chỉ chứa câu lệnh SQLAlchemy 2.0 Async, dùng `selectinload` tránh N+1
          query và hỗ trợ khóa dòng `SELECT ... FOR UPDATE` khi cập nhật đơn.
"""

from datetime import date, datetime, timezone
from typing import List, Optional, Tuple
from uuid import UUID

from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models.order import (
    Customer,
    CustomerAddress,
    Order,
    OrderStatusHistory,
)


class OrderRepository:
    """Repository thao tác SQLAlchemy 2.0 Async cho Khách hàng và Đơn hàng."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    def _supports_row_lock(self) -> bool:
        """Kiểm tra dialect hiện tại có hỗ trợ `SELECT ... FOR UPDATE` hay không."""
        bind = self.session.bind
        dialect_name = bind.dialect.name if bind is not None else ""
        return "sqlite" not in dialect_name.lower()

    # =========================================================================
    # 1. TRUY VẤN KHÁCH HÀNG & ĐỊA CHỈ (CUSTOMERS - FR-D04)
    # =========================================================================
    async def get_customer_by_id(
        self, customer_id: UUID, for_update: bool = False
    ) -> Optional[Customer]:
        """Tìm khách hàng theo UUID kèm danh sách địa chỉ giao hàng."""
        stmt = (
            select(Customer)
            .options(selectinload(Customer.addresses))
            .where(Customer.id == customer_id)
        )
        if for_update and self._supports_row_lock():
            stmt = stmt.with_for_update()
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_customer_by_phone(self, phone: str) -> Optional[Customer]:
        """Tìm khách hàng theo số điện thoại duy nhất."""
        stmt = (
            select(Customer)
            .options(selectinload(Customer.addresses))
            .where(Customer.phone == phone)
        )
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_customer_by_user_id(self, user_id: UUID) -> Optional[Customer]:
        """Tìm hồ sơ khách hàng theo `user_id` liên kết Auth Service."""
        stmt = (
            select(Customer)
            .options(selectinload(Customer.addresses))
            .where(Customer.user_id == user_id)
        )
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def list_customers(
        self,
        search: Optional[str] = None,
        user_id: Optional[UUID] = None,
        tier: Optional[str] = None,
        is_loyalty_member: Optional[bool] = None,
        page: int = 1,
        limit: int = 20,
    ) -> Tuple[List[Customer], int]:
        """
        Truy vấn danh sách khách hàng có tìm kiếm theo tên/SĐT/email,
        lọc theo `user_id` (khi CUSTOMER tự xem), `tier`, `is_loyalty_member` và phân trang.
        """
        filters = []
        if user_id is not None:
            filters.append(Customer.user_id == user_id)
        if tier:
            filters.append(Customer.tier == tier.upper())
        if is_loyalty_member is not None:
            filters.append(Customer.is_loyalty_member.is_(is_loyalty_member))
        if search and search.strip():
            pattern = f"%{search.strip()}%"
            filters.append(
                or_(
                    Customer.full_name.ilike(pattern),
                    Customer.phone.ilike(pattern),
                    Customer.email.ilike(pattern),
                )
            )

        count_stmt = select(func.count(Customer.id))
        if filters:
            count_stmt = count_stmt.where(and_(*filters))
        total = int((await self.session.execute(count_stmt)).scalar_one())

        offset = max(0, (page - 1) * limit)
        stmt = (
            select(Customer)
            .options(selectinload(Customer.addresses))
            .order_by(Customer.created_at.desc(), Customer.full_name.asc())
            .offset(offset)
            .limit(limit)
        )
        if filters:
            stmt = stmt.where(and_(*filters))

        result = await self.session.execute(stmt)
        return list(result.scalars().all()), total

    def add_customer(self, customer: Customer) -> None:
        """Thêm đối tượng `Customer` mới vào session."""
        self.session.add(customer)

    async def clear_default_addresses(self, customer_id: UUID) -> None:
        """Gỡ cờ `is_default` khỏi toàn bộ địa chỉ cũ trước khi đặt mặc định mới."""
        stmt = (
            update(CustomerAddress)
            .where(CustomerAddress.customer_id == customer_id)
            .values(is_default=False)
        )
        await self.session.execute(stmt)

    def add_customer_address(self, address: CustomerAddress) -> None:
        """Thêm đối tượng `CustomerAddress` mới vào session."""
        self.session.add(address)

    async def list_customer_addresses(self, customer_id: UUID) -> List[CustomerAddress]:
        """Lấy toàn bộ sổ địa chỉ của một khách hàng, ưu tiên địa chỉ mặc định."""
        stmt = (
            select(CustomerAddress)
            .where(CustomerAddress.customer_id == customer_id)
            .order_by(
                CustomerAddress.is_default.desc(),
                CustomerAddress.created_at.desc(),
            )
        )
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    # =========================================================================
    # 2. TRUY VẤN ĐƠN HÀNG & LỊCH SỬ TRẠNG THÁI (ORDERS - FR-D01..D11)
    # =========================================================================
    async def get_order_by_id(
        self, order_id: UUID, for_update: bool = False
    ) -> Optional[Order]:
        """
        Lấy chi tiết đơn hàng kèm thông tin khách hàng, dòng hàng và lịch sử trạng thái.
        Hỗ trợ khóa dòng `FOR UPDATE` khi chuyển trạng thái, hủy đơn hoặc đồng bộ thanh toán.
        """
        stmt = (
            select(Order)
            .options(
                selectinload(Order.customer),
                selectinload(Order.items),
                selectinload(Order.status_history),
            )
            .execution_options(populate_existing=True)
            .where(Order.id == order_id)
        )
        if for_update and self._supports_row_lock():
            stmt = stmt.with_for_update()

        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_order_by_idempotency_key(
        self, idempotency_key: str
    ) -> Optional[Order]:
        """Tìm đơn hàng theo `idempotency_key` để đảm bảo chống tạo đơn trùng (AC-05)."""
        stmt = (
            select(Order)
            .options(
                selectinload(Order.customer),
                selectinload(Order.items),
                selectinload(Order.status_history),
            )
            .where(Order.idempotency_key == idempotency_key)
        )
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def list_order_codes_by_prefix(self, prefix: str) -> List[str]:
        """Lấy danh sách `order_code` theo tiền tố ngày `ORD-YYYYMMDD-`."""
        stmt = select(Order.order_code).where(Order.order_code.like(f"{prefix}%"))
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def order_code_exists(self, order_code: str) -> bool:
        """Kiểm tra `order_code` đã tồn tại trong bảng `orders` hay chưa."""
        stmt = select(Order.id).where(Order.order_code == order_code).limit(1)
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none() is not None

    async def list_orders(
        self,
        *,
        channel: Optional[str] = None,
        status: Optional[str] = None,
        payment_status: Optional[str] = None,
        customer_id: Optional[UUID] = None,
        customer_user_id: Optional[UUID] = None,
        from_date: Optional[date] = None,
        to_date: Optional[date] = None,
        search: Optional[str] = None,
        page: int = 1,
        limit: int = 20,
    ) -> Tuple[List[Order], int]:
        """
        Truy vấn danh sách đơn hàng có lọc đa tiêu chí (kênh, trạng thái, thanh toán,
        khách hàng, khoảng ngày, từ khóa tìm kiếm) và phân trang.
        """
        filters = []
        need_customer_join = False

        if channel:
            filters.append(Order.channel == channel.upper())
        if status:
            filters.append(Order.status == status.upper())
        if payment_status:
            filters.append(Order.payment_status == payment_status.upper())
        if customer_id is not None:
            filters.append(Order.customer_id == customer_id)
        if customer_user_id is not None:
            need_customer_join = True
            filters.append(Customer.user_id == customer_user_id)
        if from_date:
            filters.append(
                Order.created_at
                >= datetime.combine(from_date, datetime.min.time(), tzinfo=timezone.utc)
            )
        if to_date:
            filters.append(
                Order.created_at
                <= datetime.combine(to_date, datetime.max.time(), tzinfo=timezone.utc)
            )
        if search and search.strip():
            need_customer_join = True
            pattern = f"%{search.strip()}%"
            filters.append(
                or_(
                    Order.order_code.ilike(pattern),
                    Customer.full_name.ilike(pattern),
                    Customer.phone.ilike(pattern),
                )
            )

        count_stmt = select(func.count(Order.id))
        stmt = select(Order).options(selectinload(Order.customer))

        if need_customer_join:
            count_stmt = count_stmt.outerjoin(Customer, Order.customer_id == Customer.id)
            stmt = stmt.outerjoin(Customer, Order.customer_id == Customer.id)

        if filters:
            combined = and_(*filters)
            count_stmt = count_stmt.where(combined)
            stmt = stmt.where(combined)

        total = int((await self.session.execute(count_stmt)).scalar_one())

        offset = max(0, (page - 1) * limit)
        stmt = (
            stmt.order_by(Order.created_at.desc(), Order.order_code.desc())
            .offset(offset)
            .limit(limit)
        )

        result = await self.session.execute(stmt)
        return list(result.scalars().all()), total

    async def list_order_history(self, order_id: UUID) -> List[OrderStatusHistory]:
        """Lấy toàn bộ lịch sử chuyển trạng thái của một đơn hàng theo thứ tự thời gian."""
        stmt = (
            select(OrderStatusHistory)
            .where(OrderStatusHistory.order_id == order_id)
            .order_by(OrderStatusHistory.changed_at.asc())
        )
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def get_overdue_pending_orders(
        self, cutoff_time: datetime, limit: int = 50
    ) -> List[Order]:
        """
        Tìm các đơn hàng đang `PENDING_PAYMENT` đã quá thời hạn TTL + grace (`created_at <= cutoff_time`).
        Dùng `SELECT ... FOR UPDATE SKIP LOCKED` trên PostgreSQL để an toàn khi chạy nhiều worker.
        """
        stmt = (
            select(Order)
            .options(
                selectinload(Order.customer),
                selectinload(Order.items),
                selectinload(Order.status_history),
            )
            .where(
                and_(
                    Order.status == "PENDING_PAYMENT",
                    Order.created_at <= cutoff_time,
                )
            )
            .order_by(Order.created_at.asc())
            .limit(limit)
        )
        if self._supports_row_lock():
            stmt = stmt.with_for_update(skip_locked=True, of=Order)

        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def list_pending_online_orders_by_customer(
        self, customer_id: UUID
    ) -> List[Order]:
        """Lấy các đơn ONLINE đang `PENDING_PAYMENT` của một khách hàng (chống spam giữ kho)."""
        stmt = (
            select(Order)
            .where(
                and_(
                    Order.customer_id == customer_id,
                    Order.channel == "ONLINE",
                    Order.status == "PENDING_PAYMENT",
                )
            )
            .order_by(Order.created_at.desc())
        )
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    def add_order(self, order: Order) -> None:
        """Thêm đối tượng `Order` (cùng các `OrderItem` và `OrderStatusHistory`) vào session."""
        self.session.add(order)

    def add_status_history(self, entry: OrderStatusHistory) -> None:
        """Ghi thêm một bản ghi vào nhật ký chuyển trạng thái đơn hàng."""
        self.session.add(entry)
