"""
Module: app.services.coupon_service (Order Service)
Nhiệm vụ: Xử lý toàn bộ nghiệp vụ Mã khuyến mãi / Voucher (`coupons`, `coupon_redemptions`):
          - CRUD mã khuyến mãi cho `MANAGER`/`ADMIN` (4 loại: `PERCENT` có trần
            `max_discount_amount`, `FIXED_AMOUNT`, `FREESHIP`, `COMBO`).
          - Liệt kê mã khả dụng theo hạng thành viên, kênh và voucher cá nhân (sinh nhật).
          - Kiểm tra điều kiện & tính toán giảm giá phía backend (`validate_and_calculate_discount`)
            dùng chung cho API xem trước (`POST /coupons/validate`) và tạo đơn (`create_order`).
          - Giữ lượt nguyên tử (`RESERVED`), chốt dùng (`REDEEMED`) và hoàn lượt (`RELEASED`)
            theo đúng vòng đời đơn hàng (giống giữ kho FEFO).
"""

from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from math import ceil
from typing import Any, Dict, List, Optional, Tuple
from uuid import UUID

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import Actor
from app.core.exceptions import AppError
from app.models.coupon import Coupon, CouponRedemption
from app.models.order import Customer
from app.repositories.coupon_repository import CouponRepository
from app.repositories.order_repository import OrderRepository
from app.schemas.coupon import (
    CouponCreateRequest,
    CouponDetailResponse,
    CouponListResponse,
    CouponRedemptionResponse,
    CouponResponse,
    CouponUpdateRequest,
)

TWO_PLACES = Decimal("0.01")
ZERO_MONEY = Decimal("0.00")


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _q2(amount: Decimal) -> Decimal:
    return Decimal(amount).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)


@dataclass(frozen=True)
class EvaluatedCoupon:
    """Kết quả kiểm tra và tính toán giảm giá của một mã khuyến mãi hợp lệ."""

    coupon: Coupon
    discount_amount: Decimal
    message: str


class CouponService:
    """Dịch vụ nghiệp vụ quản lý và áp dụng Mã khuyến mãi (Voucher / Coupon)."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.repo = CouponRepository(session)
        self.order_repo = OrderRepository(session)

    # =========================================================================
    # 1. CHUYỂN ĐỔI DTO & CRUD QUẢN TRỊ MÃ KHUYẾN MÃI
    # =========================================================================
    @staticmethod
    def _to_coupon_response(coupon: Coupon) -> CouponResponse:
        remaining: Optional[int] = None
        if coupon.usage_limit is not None:
            remaining = max(0, coupon.usage_limit - coupon.used_count)
        return CouponResponse(
            id=coupon.id,
            code=coupon.code,
            name=coupon.name,
            description=coupon.description,
            discount_type=coupon.discount_type,  # type: ignore[arg-type]
            discount_value=_q2(coupon.discount_value),
            max_discount_amount=(
                _q2(coupon.max_discount_amount)
                if coupon.max_discount_amount is not None
                else None
            ),
            min_order_amount=_q2(coupon.min_order_amount),
            valid_from=coupon.valid_from,
            valid_to=coupon.valid_to,
            usage_limit=coupon.usage_limit,
            used_count=coupon.used_count,
            remaining_uses=remaining,
            per_user_limit=coupon.per_user_limit,
            eligible_tiers=list(coupon.eligible_tiers) if coupon.eligible_tiers else None,
            applicable_product_ids=(
                list(coupon.applicable_product_ids)
                if coupon.applicable_product_ids
                else None
            ),
            channel=coupon.channel,  # type: ignore[arg-type]
            target_customer_id=coupon.target_customer_id,
            source_type=coupon.source_type,  # type: ignore[arg-type]
            is_active=coupon.is_active,
            created_by_user_id=coupon.created_by_user_id,
            created_at=coupon.created_at,
            updated_at=coupon.updated_at,
        )

    @classmethod
    def _to_coupon_detail(cls, coupon: Coupon) -> CouponDetailResponse:
        base = cls._to_coupon_response(coupon)
        redemptions = sorted(
            coupon.redemptions or [],
            key=lambda r: r.reserved_at,
            reverse=True,
        )
        return CouponDetailResponse(
            **base.model_dump(),
            redemptions=[
                CouponRedemptionResponse.model_validate(r) for r in redemptions
            ],
        )

    async def create_coupon(
        self, payload: CouponCreateRequest, actor: Actor
    ) -> CouponResponse:
        """Tạo mã khuyến mãi mới (trùng `code` trả `409 COUPON_CODE_EXISTS`)."""
        existing = await self.repo.get_by_code(payload.code)
        if existing is not None:
            raise AppError(
                status_code=409,
                code="COUPON_CODE_EXISTS",
                message=f"Mã khuyến mãi '{payload.code}' đã tồn tại.",
                details={"code": payload.code},
            )

        if payload.target_customer_id is not None:
            cust = await self.order_repo.get_customer_by_id(payload.target_customer_id)
            if not cust:
                raise AppError(
                    status_code=404,
                    code="CUSTOMER_NOT_FOUND",
                    message=f"Không tìm thấy khách hàng mục tiêu {payload.target_customer_id}.",
                )

        coupon = Coupon(
            code=payload.code,
            name=payload.name,
            description=payload.description,
            discount_type=payload.discount_type,
            discount_value=_q2(payload.discount_value),
            max_discount_amount=(
                _q2(payload.max_discount_amount)
                if payload.max_discount_amount is not None
                else None
            ),
            min_order_amount=_q2(payload.min_order_amount),
            valid_from=_ensure_utc(payload.valid_from),
            valid_to=_ensure_utc(payload.valid_to),
            usage_limit=payload.usage_limit,
            used_count=0,
            per_user_limit=payload.per_user_limit,
            eligible_tiers=(
                [t.upper() for t in payload.eligible_tiers]
                if payload.eligible_tiers
                else None
            ),
            applicable_product_ids=(
                [str(pid) for pid in payload.applicable_product_ids]
                if payload.applicable_product_ids
                else None
            ),
            channel=payload.channel,
            target_customer_id=payload.target_customer_id,
            source_type="MANUAL",
            is_active=payload.is_active,
            created_by_user_id=actor.id,
        )
        self.repo.add_coupon(coupon)
        try:
            await self.session.commit()
        except IntegrityError as exc:
            await self.session.rollback()
            raise AppError(
                status_code=409,
                code="COUPON_CODE_EXISTS",
                message=f"Mã khuyến mãi '{payload.code}' đã tồn tại.",
            ) from exc

        await self.session.refresh(coupon)
        return self._to_coupon_response(coupon)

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
    ) -> CouponListResponse:
        """Lấy danh sách mã khuyến mãi quản trị có lọc và phân trang."""
        items, total = await self.repo.list_coupons(
            search=search,
            discount_type=discount_type,
            channel=channel,
            is_active=is_active,
            source_type=source_type,
            page=page,
            limit=limit,
        )
        pages = ceil(total / limit) if total > 0 and limit > 0 else 0
        return CouponListResponse(
            items=[self._to_coupon_response(c) for c in items],
            total=total,
            page=page,
            limit=limit,
            pages=pages,
        )

    async def get_coupon_detail(self, coupon_id: UUID) -> CouponDetailResponse:
        """Xem chi tiết mã khuyến mãi kèm lịch sử giữ/dùng/hoàn lượt."""
        coupon = await self.repo.get_by_id(coupon_id, include_redemptions=True)
        if not coupon:
            raise AppError(
                status_code=404,
                code="COUPON_NOT_FOUND",
                message=f"Không tìm thấy mã khuyến mãi {coupon_id}.",
            )
        return self._to_coupon_detail(coupon)

    async def update_coupon(
        self, coupon_id: UUID, payload: CouponUpdateRequest
    ) -> CouponResponse:
        """
        Cập nhật cấu hình mã khuyến mãi.
        Hóa đơn cũ đã lưu `coupon_code_snapshot` & `discount_amount` nên không bị sai lệch.
        """
        coupon = await self.repo.get_by_id(coupon_id)
        if not coupon:
            raise AppError(
                status_code=404,
                code="COUPON_NOT_FOUND",
                message=f"Không tìm thấy mã khuyến mãi {coupon_id}.",
            )

        updates = payload.model_dump(exclude_unset=True)
        new_valid_from = _ensure_utc(updates.get("valid_from") or coupon.valid_from)
        new_valid_to = _ensure_utc(updates.get("valid_to") or coupon.valid_to)
        if new_valid_to <= new_valid_from:
            raise AppError(
                status_code=422,
                code="INVALID_COUPON_WINDOW",
                message="Thời điểm kết thúc (valid_to) phải lớn hơn thời điểm bắt đầu (valid_from).",
            )

        if "usage_limit" in updates and updates["usage_limit"] is not None:
            if updates["usage_limit"] < coupon.used_count:
                raise AppError(
                    status_code=400,
                    code="INVALID_USAGE_LIMIT",
                    message=(
                        f"Giới hạn lượt dùng mới ({updates['usage_limit']}) không được nhỏ hơn "
                        f"số lượt đã sử dụng ({coupon.used_count})."
                    ),
                )

        if "discount_value" in updates and updates["discount_value"] is not None:
            dv = _q2(updates["discount_value"])
            if coupon.discount_type == "PERCENT" and (dv <= ZERO_MONEY or dv > Decimal("100")):
                raise AppError(
                    status_code=422,
                    code="INVALID_DISCOUNT_VALUE",
                    message="Mã giảm phần trăm (PERCENT) phải có giá trị trong khoảng (0, 100].",
                )
            updates["discount_value"] = dv

        if "max_discount_amount" in updates and updates["max_discount_amount"] is not None:
            updates["max_discount_amount"] = _q2(updates["max_discount_amount"])
        if "min_order_amount" in updates and updates["min_order_amount"] is not None:
            updates["min_order_amount"] = _q2(updates["min_order_amount"])
        if "eligible_tiers" in updates and updates["eligible_tiers"] is not None:
            updates["eligible_tiers"] = [t.upper() for t in updates["eligible_tiers"]]
        if "applicable_product_ids" in updates and updates["applicable_product_ids"] is not None:
            updates["applicable_product_ids"] = [
                str(pid) for pid in updates["applicable_product_ids"]
            ]
        if "valid_from" in updates and updates["valid_from"] is not None:
            updates["valid_from"] = new_valid_from
        if "valid_to" in updates and updates["valid_to"] is not None:
            updates["valid_to"] = new_valid_to

        for key, value in updates.items():
            setattr(coupon, key, value)
        coupon.updated_at = _utc_now()

        await self.session.commit()
        await self.session.refresh(coupon)
        return self._to_coupon_response(coupon)

    async def deactivate_or_delete_coupon(self, coupon_id: UUID) -> Dict[str, str]:
        """Xóa mã nếu chưa từng có lượt dùng; ngược lại chuyển `is_active = False` để bảo toàn lịch sử."""
        coupon = await self.repo.get_by_id(coupon_id)
        if not coupon:
            raise AppError(
                status_code=404,
                code="COUPON_NOT_FOUND",
                message=f"Không tìm thấy mã khuyến mãi {coupon_id}.",
            )

        if await self.repo.has_any_redemptions(coupon.id):
            coupon.is_active = False
            coupon.updated_at = _utc_now()
            await self.session.commit()
            return {
                "action": "DEACTIVATED",
                "message": f"Mã '{coupon.code}' đã từng được sử dụng nên đã được chuyển sang trạng thái tạm ngưng.",
            }

        code = coupon.code
        await self.repo.delete_coupon(coupon)
        await self.session.commit()
        return {
            "action": "DELETED",
            "message": f"Đã xóa vĩnh viễn mã khuyến mãi '{code}'.",
        }

    # =========================================================================
    # 2. DANH SÁCH MÃ KHẢ DỤNG CHO KHÁCH HÀNG / POS & KHUYẾN MÃI CÔNG KHAI
    # =========================================================================
    async def list_public_coupons(
        self,
        *,
        channel: str = "ONLINE",
        discount_type: Optional[str] = None,
    ) -> List[CouponResponse]:
        """
        Trả về các mã khuyến mãi công khai (`target_customer_id IS NULL`) đang hiệu lực
        và còn lượt sử dụng. Dùng cho trang `/promotions`, banner `/shop` và AI Chatbot.
        """
        now = _utc_now()
        candidates = await self.repo.list_active_window_coupons(
            now=now,
            channel=channel,
            customer_id=None,
        )
        if discount_type:
            target_type = discount_type.strip().upper()
            candidates = [c for c in candidates if c.discount_type == target_type]
        return [self._to_coupon_response(c) for c in candidates]

    async def list_available_coupons(
        self,
        *,
        actor: Actor,
        channel: str = "ONLINE",
        customer_id: Optional[UUID] = None,
    ) -> List[CouponResponse]:
        """
        Trả về các mã đang hiệu lực mà khách hàng đủ điều kiện áp dụng:
        - Bao gồm mã công khai theo kênh/hạng và voucher cá nhân (voucher sinh nhật).
        - Loại trừ các mã khách đã dùng hết `per_user_limit`.
        """
        now = _utc_now()
        customer: Optional[Customer] = None

        if actor.role == "CUSTOMER":
            customer = await self.order_repo.get_customer_by_user_id(actor.id)
        elif customer_id is not None:
            customer = await self.order_repo.get_customer_by_id(customer_id)

        candidates = await self.repo.list_active_window_coupons(
            now=now,
            channel=channel,
            customer_id=customer.id if customer else None,
        )

        eligible: List[CouponResponse] = []
        for coupon in candidates:
            if coupon.eligible_tiers:
                if (
                    customer is None
                    or not customer.is_loyalty_member
                    or customer.tier.upper() not in {t.upper() for t in coupon.eligible_tiers}
                ):
                    continue
            if customer is not None:
                used_by_user = await self.repo.count_customer_active_redemptions(
                    coupon.id, customer.id
                )
                if used_by_user >= coupon.per_user_limit:
                    continue
            eligible.append(self._to_coupon_response(coupon))

        return eligible

    # =========================================================================
    # 3. KIỂM TRA ĐIỀU KIỆN & TÍNH GIẢM GIÁ PHÍA SERVER
    # =========================================================================
    async def validate_and_calculate_discount(
        self,
        *,
        code: str,
        channel: str,
        customer: Optional[Customer],
        item_lines: List[Tuple[UUID, Decimal, Decimal]],
        subtotal: Decimal,
        effective_shipping_fee: Decimal,
        now: Optional[datetime] = None,
    ) -> EvaluatedCoupon:
        """
        Xác thực toàn diện mã khuyến mãi và tính chính xác số tiền giảm giá bằng `Decimal`:
        - `item_lines`: danh sách `(product_id, quantity, line_total)` đã lấy giá từ Catalog.
        - Ném `AppError` mã lỗi tường minh khi mã không tồn tại, hết hạn, sai kênh,
          chưa đủ đơn tối thiểu, sai hạng, không đủ combo hoặc hết lượt.
        """
        check_now = now or _utc_now()
        normalized_code = code.strip().upper()
        coupon = await self.repo.get_by_code(normalized_code)
        if not coupon:
            raise AppError(
                status_code=404,
                code="COUPON_NOT_FOUND",
                message=f"Mã khuyến mãi '{normalized_code}' không tồn tại.",
                details={"coupon_code": normalized_code},
            )

        if not coupon.is_active:
            raise AppError(
                status_code=400,
                code="COUPON_INACTIVE",
                message=f"Mã khuyến mãi '{coupon.code}' hiện đã bị tạm ngưng.",
            )

        valid_from = _ensure_utc(coupon.valid_from)
        valid_to = _ensure_utc(coupon.valid_to)
        if check_now < valid_from:
            raise AppError(
                status_code=400,
                code="COUPON_NOT_STARTED",
                message=f"Mã khuyến mãi '{coupon.code}' chưa đến thời gian áp dụng.",
            )
        if check_now > valid_to:
            raise AppError(
                status_code=400,
                code="COUPON_EXPIRED",
                message=f"Mã khuyến mãi '{coupon.code}' đã hết hạn sử dụng.",
            )

        upper_channel = channel.upper()
        if coupon.channel != "ALL" and coupon.channel != upper_channel:
            raise AppError(
                status_code=400,
                code="COUPON_CHANNEL_MISMATCH",
                message=f"Mã '{coupon.code}' chỉ áp dụng cho kênh {coupon.channel}.",
                details={"allowed_channel": coupon.channel, "current_channel": upper_channel},
            )

        # Kiểm tra voucher cá nhân (VD: voucher sinh nhật)
        if coupon.target_customer_id is not None:
            if customer is None or customer.id != coupon.target_customer_id:
                raise AppError(
                    status_code=403,
                    code="COUPON_NOT_ASSIGNED_TO_CUSTOMER",
                    message=f"Mã '{coupon.code}' là ưu đãi cá nhân dành riêng cho khách hàng khác.",
                )

        # Kiểm tra điều kiện hạng thành viên
        if coupon.eligible_tiers:
            allowed_tiers = {t.upper() for t in coupon.eligible_tiers}
            if customer is None or not customer.is_loyalty_member:
                raise AppError(
                    status_code=400,
                    code="COUPON_MEMBERSHIP_REQUIRED",
                    message=(
                        f"Mã '{coupon.code}' chỉ dành cho thành viên thân thiết hạng "
                        f"{', '.join(sorted(allowed_tiers))}."
                    ),
                    details={"eligible_tiers": sorted(allowed_tiers)},
                )
            if customer.tier.upper() not in allowed_tiers:
                raise AppError(
                    status_code=400,
                    code="COUPON_TIER_NOT_ELIGIBLE",
                    message=(
                        f"Hạng hiện tại ({customer.tier}) chưa đủ điều kiện dùng mã '{coupon.code}' "
                        f"(yêu cầu: {', '.join(sorted(allowed_tiers))})."
                    ),
                    details={
                        "current_tier": customer.tier,
                        "eligible_tiers": sorted(allowed_tiers),
                    },
                )

        # Kiểm tra lượt sử dụng tổng (pre-check trước khi trừ nguyên tử lúc tạo đơn)
        if coupon.usage_limit is not None and coupon.used_count >= coupon.usage_limit:
            raise AppError(
                status_code=409,
                code="COUPON_USAGE_LIMIT_EXCEEDED",
                message=f"Mã khuyến mãi '{coupon.code}' đã hết lượt sử dụng.",
            )

        # Kiểm tra giới hạn lượt dùng theo từng khách hàng
        if customer is not None:
            user_used = await self.repo.count_customer_active_redemptions(
                coupon.id, customer.id
            )
            if user_used >= coupon.per_user_limit:
                raise AppError(
                    status_code=400,
                    code="COUPON_PER_USER_LIMIT_EXCEEDED",
                    message=(
                        f"Bạn đã sử dụng hết lượt áp dụng ({coupon.per_user_limit} lượt) "
                        f"cho mã '{coupon.code}'."
                    ),
                )

        # Kiểm tra đơn hàng tối thiểu
        min_order = _q2(coupon.min_order_amount)
        if subtotal < min_order:
            raise AppError(
                status_code=400,
                code="COUPON_MIN_ORDER_NOT_MET",
                message=(
                    f"Đơn hàng cần tối thiểu {min_order:,.0f}₫ để áp dụng mã '{coupon.code}' "
                    f"(hiện tại: {subtotal:,.0f}₫)."
                ),
                details={
                    "min_order_amount": f"{min_order:.2f}",
                    "current_subtotal": f"{subtotal:.2f}",
                },
            )

        # Gom sản phẩm trong giỏ để tính `applicable_subtotal` / điều kiện `COMBO`
        qty_by_pid: Dict[str, Decimal] = {}
        line_total_by_pid: Dict[str, Decimal] = {}
        for pid, qty, line_total in item_lines:
            key = str(pid)
            qty_by_pid[key] = qty_by_pid.get(key, Decimal("0.000")) + qty
            line_total_by_pid[key] = line_total_by_pid.get(key, ZERO_MONEY) + line_total

        applicable_pids = (
            [str(pid) for pid in coupon.applicable_product_ids]
            if coupon.applicable_product_ids
            else []
        )

        if coupon.discount_type == "COMBO":
            if not applicable_pids:
                raise AppError(
                    status_code=400,
                    code="COUPON_COMBO_INVALID",
                    message=f"Mã combo '{coupon.code}' chưa được cấu hình sản phẩm áp dụng.",
                )
            if len(applicable_pids) == 1:
                pid0 = applicable_pids[0]
                if qty_by_pid.get(pid0, Decimal("0.000")) < Decimal("2.000"):
                    raise AppError(
                        status_code=400,
                        code="COUPON_COMBO_NOT_MET",
                        message=f"Mã combo '{coupon.code}' yêu cầu mua tối thiểu 2 đơn vị sản phẩm trong gói combo.",
                    )
                combo_subtotal = line_total_by_pid.get(pid0, ZERO_MONEY)
            else:
                missing = [pid for pid in applicable_pids if pid not in qty_by_pid]
                if missing:
                    raise AppError(
                        status_code=400,
                        code="COUPON_COMBO_NOT_MET",
                        message=f"Giỏ hàng chưa đủ tất cả sản phẩm thuộc gói combo '{coupon.code}'.",
                        details={"missing_product_ids": missing},
                    )
                combo_subtotal = sum(
                    (line_total_by_pid[pid] for pid in applicable_pids), ZERO_MONEY
                )

            discount = min(_q2(coupon.discount_value), _q2(combo_subtotal))
            if coupon.max_discount_amount is not None:
                discount = min(discount, _q2(coupon.max_discount_amount))
            return EvaluatedCoupon(
                coupon=coupon,
                discount_amount=_q2(discount),
                message=f"Áp dụng thành công mã combo '{coupon.code}' (-{discount:,.0f}₫).",
            )

        # Với PERCENT / FIXED_AMOUNT / FREESHIP
        if applicable_pids:
            applicable_set = set(applicable_pids)
            applicable_subtotal = sum(
                (
                    lt
                    for pid_str, lt in line_total_by_pid.items()
                    if pid_str in applicable_set
                ),
                ZERO_MONEY,
            )
            if applicable_subtotal <= ZERO_MONEY:
                raise AppError(
                    status_code=400,
                    code="COUPON_PRODUCT_NOT_APPLICABLE",
                    message=f"Giỏ hàng không có sản phẩm nào thuộc phạm vi áp dụng của mã '{coupon.code}'.",
                )
        else:
            applicable_subtotal = subtotal

        if coupon.discount_type == "PERCENT":
            raw = _q2(applicable_subtotal * _q2(coupon.discount_value) / Decimal("100"))
            if coupon.max_discount_amount is not None:
                raw = min(raw, _q2(coupon.max_discount_amount))
            discount = min(raw, _q2(applicable_subtotal))
            msg = f"Áp dụng mã '{coupon.code}' giảm {coupon.discount_value:.0f}% (-{discount:,.0f}₫)."
            return EvaluatedCoupon(coupon=coupon, discount_amount=_q2(discount), message=msg)

        if coupon.discount_type == "FIXED_AMOUNT":
            discount = min(_q2(coupon.discount_value), _q2(applicable_subtotal))
            if coupon.max_discount_amount is not None:
                discount = min(discount, _q2(coupon.max_discount_amount))
            msg = f"Áp dụng mã '{coupon.code}' giảm trực tiếp -{discount:,.0f}₫."
            return EvaluatedCoupon(coupon=coupon, discount_amount=_q2(discount), message=msg)

        # FREESHIP
        ship_fee = _q2(effective_shipping_fee)
        if ship_fee <= ZERO_MONEY:
            return EvaluatedCoupon(
                coupon=coupon,
                discount_amount=ZERO_MONEY,
                message=f"Đơn hàng đã được miễn phí giao hàng (mã '{coupon.code}' giảm 0₫).",
            )
        if coupon.discount_value > ZERO_MONEY:
            discount = min(ship_fee, _q2(coupon.discount_value))
        else:
            discount = ship_fee
        if coupon.max_discount_amount is not None:
            discount = min(discount, _q2(coupon.max_discount_amount))
        msg = f"Áp dụng mã miễn phí giao hàng '{coupon.code}' (-{discount:,.0f}₫ phí ship)."
        return EvaluatedCoupon(coupon=coupon, discount_amount=_q2(discount), message=msg)

    # =========================================================================
    # 4. GIỮ, CHỐT & HOÀN LƯỢT MÃ NGUYÊN TỬ THEO VÒNG ĐỜI ĐƠN HÀNG (IN-TX)
    # =========================================================================
    async def reserve_coupon_in_tx(
        self,
        *,
        coupon: Coupon,
        order_id: UUID,
        customer_id: Optional[UUID],
        discount_amount: Decimal,
        now: datetime,
    ) -> CouponRedemption:
        """
        Giữ lượt mã nguyên tử bên trong transaction tạo đơn:
        - `UPDATE coupons SET used_count = used_count + 1 WHERE id = :id AND used_count < usage_limit`
        - Nếu `rowcount == 0` -> ném `409 COUPON_USAGE_LIMIT_EXCEEDED` (để caller rollback & nhả kho).
        - Ghi bản ghi `coupon_redemptions(status='RESERVED')`.
        """
        # Kiểm tra lại per_user_limit ngay trong transaction sau khi khóa khách hàng
        if customer_id is not None:
            used_by_user = await self.repo.count_customer_active_redemptions(
                coupon.id, customer_id
            )
            if used_by_user >= coupon.per_user_limit:
                raise AppError(
                    status_code=400,
                    code="COUPON_PER_USER_LIMIT_EXCEEDED",
                    message=f"Bạn đã sử dụng hết lượt cho mã '{coupon.code}'.",
                )

        reserved_ok = await self.repo.atomic_increment_usage(coupon.id, now)
        if not reserved_ok:
            raise AppError(
                status_code=409,
                code="COUPON_USAGE_LIMIT_EXCEEDED",
                message=f"Mã khuyến mãi '{coupon.code}' vừa hết lượt sử dụng. Vui lòng chọn mã khác.",
            )

        redemption = CouponRedemption(
            coupon_id=coupon.id,
            order_id=order_id,
            customer_id=customer_id,
            coupon_code_snapshot=coupon.code,
            discount_amount=_q2(discount_amount),
            status="RESERVED",
            reserved_at=now,
        )
        self.repo.add_redemption(redemption)
        return redemption

    async def mark_coupon_redeemed_in_tx(self, order_id: UUID, now: datetime) -> bool:
        """Đổi `coupon_redemptions.status` từ `RESERVED` sang `REDEEMED` khi đơn thanh toán."""
        return await self.repo.mark_redemption_redeemed(order_id, now)

    async def release_coupon_in_tx(
        self, order_id: UUID, reason: str, now: datetime
    ) -> bool:
        """Hoàn lượt mã (`RESERVED` -> `RELEASED`, giảm `used_count`) khi đơn hủy/hết hạn/thất bại."""
        return await self.repo.atomic_release_redemption_for_order(order_id, reason, now)

    async def reapply_redeemed_in_tx(
        self, order_id: UUID, now: datetime
    ) -> Dict[str, Any]:
        """
        Khôi phục lượt sử dụng mã khi đơn EXPIRED được khôi phục do thanh toán đến muộn.
        - Bỏ qua kiểm tra `usage_limit` để giữ nguyên ưu đãi khách đã thanh toán.
        - Ghi nhận `coupon_overshoot = True` nếu `used_count > usage_limit` để Manager theo dõi.
        """
        redemption = await self.repo.get_redemption_by_order_id(order_id)
        if redemption is None:
            return {"reapplied": False, "coupon_overshoot": False}
        if redemption.status == "REDEEMED":
            return {
                "reapplied": False,
                "already_redeemed": True,
                "coupon_code": redemption.coupon_code_snapshot,
                "coupon_overshoot": False,
            }

        coupon = await self.repo.get_by_id(redemption.coupon_id)
        redemption.status = "REDEEMED"
        redemption.redeemed_at = now
        overshoot = False
        if coupon is not None:
            if coupon.usage_limit is not None and int(coupon.used_count or 0) >= int(coupon.usage_limit):
                # Giữ nguyên CHECK constraint chk_coupons_used_lte_limit trong DB;
                # vẫn chốt redemption=REDEEMED để bảo toàn ưu đãi khách đã trả tiền
                # và báo cờ coupon_overshoot vào hồ sơ đối soát.
                overshoot = True
            else:
                coupon.used_count = int(coupon.used_count or 0) + 1
                coupon.updated_at = now
        await self.session.flush()
        return {
            "reapplied": True,
            "coupon_code": redemption.coupon_code_snapshot,
            "coupon_overshoot": overshoot,
            "used_count": int(coupon.used_count) if coupon is not None else None,
            "usage_limit": coupon.usage_limit if coupon is not None else None,
        }
