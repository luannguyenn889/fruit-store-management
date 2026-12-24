"""
Module: app.repositories.coupon_repository (Order Service)
Nhiệm vụ: Tầng truy xuất SQLAlchemy 2.0 Async cho bảng `coupons` và `coupon_redemptions`.
          Thực thi giữ lượt mã nguyên tử (`UPDATE ... WHERE used_count < usage_limit`)
          và hoàn lượt idempotent khi đơn hủy/hết hạn/thất bại.
"""

from datetime import datetime
from typing import List, Optional, Tuple
from uuid import UUID

from sqlalchemy import and_, case, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models.coupon import Coupon, CouponRedemption


class CouponRepository:
    """Repository thao tác SQLAlchemy 2.0 Async cho Mã khuyến mãi & Lượt sử dụng."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get_by_id(
        self, coupon_id: UUID, *, include_redemptions: bool = False
    ) -> Optional[Coupon]:
        """Lấy mã khuyến mãi theo UUID."""
        stmt = select(Coupon).where(Coupon.id == coupon_id)
        if include_redemptions:
            stmt = stmt.options(selectinload(Coupon.redemptions))
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_by_code(self, code: str) -> Optional[Coupon]:
        """Lấy mã khuyến mãi theo `code` chuẩn hóa chữ in hoa."""
        stmt = select(Coupon).where(Coupon.code == code.strip().upper())
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_by_auto_grant_key(self, auto_grant_key: str) -> Optional[Coupon]:
        """Kiểm tra voucher tự động (sinh nhật/tri ân) đã được phát hành hay chưa."""
        stmt = select(Coupon).where(Coupon.auto_grant_key == auto_grant_key)
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def list_coupons(
        self,
        *,
        search: Optional[str] = None,
        discount_type: Optional[str] = None,
        channel: Optional[str] = None,
        is_active: Optional[bool] = None,
        source_type: Optional[str] = None,
        page: int = 1,
        limit: int = 20,
    ) -> Tuple[List[Coupon], int]:
        """Danh sách mã khuyến mãi cho nhân viên/quản lý có lọc đa tiêu chí và phân trang."""
        filters = []
        if search and search.strip():
            pattern = f"%{search.strip()}%"
            filters.append(
                or_(
                    Coupon.code.ilike(pattern),
                    Coupon.name.ilike(pattern),
                    Coupon.description.ilike(pattern),
                )
            )
        if discount_type:
            filters.append(Coupon.discount_type == discount_type.upper())
        if channel:
            filters.append(Coupon.channel == channel.upper())
        if is_active is not None:
            filters.append(Coupon.is_active.is_(is_active))
        if source_type:
            filters.append(Coupon.source_type == source_type.upper())

        count_stmt = select(func.count(Coupon.id))
        if filters:
            count_stmt = count_stmt.where(and_(*filters))
        total = int((await self.session.execute(count_stmt)).scalar_one())

        offset = max(0, (page - 1) * limit)
        stmt = (
            select(Coupon)
            .order_by(Coupon.created_at.desc(), Coupon.code.asc())
            .offset(offset)
            .limit(limit)
        )
        if filters:
            stmt = stmt.where(and_(*filters))

        result = await self.session.execute(stmt)
        return list(result.scalars().all()), total

    async def list_active_window_coupons(
        self,
        *,
        now: datetime,
        channel: Optional[str] = None,
        customer_id: Optional[UUID] = None,
    ) -> List[Coupon]:
        """
        Lấy các mã đang hiệu lực (`is_active=True`, trong khoảng `valid_from..valid_to`,
        còn lượt dùng) thuộc loại công khai hoặc gán riêng cho `customer_id`.
        """
        filters = [
            Coupon.is_active.is_(True),
            Coupon.valid_from <= now,
            Coupon.valid_to >= now,
            or_(Coupon.usage_limit.is_(None), Coupon.used_count < Coupon.usage_limit),
        ]
        if channel:
            upper_ch = channel.upper()
            filters.append(Coupon.channel.in_(("ALL", upper_ch)))

        if customer_id is not None:
            filters.append(
                or_(
                    Coupon.target_customer_id.is_(None),
                    Coupon.target_customer_id == customer_id,
                )
            )
        else:
            filters.append(Coupon.target_customer_id.is_(None))

        stmt = (
            select(Coupon)
            .where(and_(*filters))
            .order_by(
                Coupon.target_customer_id.is_(None).asc(),
                Coupon.valid_to.asc(),
                Coupon.created_at.desc(),
            )
        )
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def count_customer_active_redemptions(
        self, coupon_id: UUID, customer_id: UUID
    ) -> int:
        """Đếm số lượt đang giữ (`RESERVED`) hoặc đã dùng (`REDEEMED`) của 1 khách hàng."""
        stmt = select(func.count(CouponRedemption.id)).where(
            and_(
                CouponRedemption.coupon_id == coupon_id,
                CouponRedemption.customer_id == customer_id,
                CouponRedemption.status.in_(("RESERVED", "REDEEMED")),
            )
        )
        return int((await self.session.execute(stmt)).scalar_one())

    async def has_any_redemptions(self, coupon_id: UUID) -> bool:
        """Kiểm tra mã khuyến mãi đã từng được giữ/sử dụng trên đơn hàng nào chưa."""
        stmt = (
            select(CouponRedemption.id)
            .where(CouponRedemption.coupon_id == coupon_id)
            .limit(1)
        )
        return (await self.session.execute(stmt)).scalar_one_or_none() is not None

    async def atomic_increment_usage(self, coupon_id: UUID, now: datetime) -> bool:
        """
        Tăng nguyên tử `used_count = used_count + 1` chỉ khi mã đang active và chưa vượt `usage_limit`.
        Trả về `True` nếu giữ lượt thành công (`rowcount == 1`), `False` nếu đã hết lượt.
        """
        stmt = (
            update(Coupon)
            .where(
                and_(
                    Coupon.id == coupon_id,
                    Coupon.is_active.is_(True),
                    or_(
                        Coupon.usage_limit.is_(None),
                        Coupon.used_count < Coupon.usage_limit,
                    ),
                )
            )
            .values(used_count=Coupon.used_count + 1, updated_at=now)
        )
        result = await self.session.execute(stmt)
        return (result.rowcount or 0) == 1

    async def get_redemption_by_order_id(
        self, order_id: UUID
    ) -> Optional[CouponRedemption]:
        """Lấy bản ghi sử dụng mã khuyến mãi của một đơn hàng."""
        stmt = select(CouponRedemption).where(CouponRedemption.order_id == order_id)
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def mark_redemption_redeemed(self, order_id: UUID, now: datetime) -> bool:
        """Chuyển trạng thái giữ lượt `RESERVED` -> `REDEEMED` khi đơn đã thanh toán."""
        stmt = (
            update(CouponRedemption)
            .where(
                and_(
                    CouponRedemption.order_id == order_id,
                    CouponRedemption.status == "RESERVED",
                )
            )
            .values(status="REDEEMED", redeemed_at=now)
        )
        result = await self.session.execute(stmt)
        return (result.rowcount or 0) == 1

    async def atomic_release_redemption_for_order(
        self, order_id: UUID, reason: str, now: datetime
    ) -> bool:
        """
        Giải phóng lượt giữ mã (`RESERVED` -> `RELEASED`) và hoàn trả `coupons.used_count`
        một cách nguyên tử, idempotent (chỉ giảm `used_count` nếu đúng 1 dòng vừa được release).
        """
        redemption = await self.get_redemption_by_order_id(order_id)
        if redemption is None or redemption.status != "RESERVED":
            return False

        rel_stmt = (
            update(CouponRedemption)
            .where(
                and_(
                    CouponRedemption.id == redemption.id,
                    CouponRedemption.status == "RESERVED",
                )
            )
            .values(
                status="RELEASED",
                released_at=now,
                release_reason=reason,
            )
        )
        rel_result = await self.session.execute(rel_stmt)
        if (rel_result.rowcount or 0) != 1:
            return False

        dec_stmt = (
            update(Coupon)
            .where(Coupon.id == redemption.coupon_id)
            .values(
                used_count=case(
                    (Coupon.used_count > 0, Coupon.used_count - 1),
                    else_=0,
                ),
                updated_at=now,
            )
        )
        await self.session.execute(dec_stmt)
        return True

    def add_coupon(self, coupon: Coupon) -> None:
        """Thêm đối tượng `Coupon` mới vào session."""
        self.session.add(coupon)

    def add_redemption(self, redemption: CouponRedemption) -> None:
        """Thêm bản ghi `CouponRedemption` vào session."""
        self.session.add(redemption)

    async def delete_coupon(self, coupon: Coupon) -> None:
        """Xóa hẳn mã khuyến mãi (chỉ gọi khi mã chưa có bất kỳ redemption nào)."""
        await self.session.delete(coupon)
