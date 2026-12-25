"""
Module: app.services.loyalty_service (Order Service)
Nhiệm vụ: Xử lý toàn bộ nghiệp vụ Khách hàng thân thiết, phân hạng VIP, sổ cái điểm
          (`loyalty_point_ledger`) và tác vụ tri ân định kỳ:
          - Chỉ tích điểm, xét hạng, áp ưu đãi hạng và tặng voucher sinh nhật cho
            khách hàng đã đồng ý đăng ký tham gia thành viên (`is_loyalty_member = True`).
          - Công thức tích điểm chuẩn (`10.000đ = 1 điểm` nhân hệ số hạng: STANDARD x1.0,
            SILVER x1.1, GOLD x1.25, VIP x1.5), chống cộng 2 lần qua `idempotency_key`.
          - Thu hồi điểm khi hoàn tiền (`REFUND_CLAWBACK`), đổi điểm giảm giá (`REDEEM`)
            & hoàn điểm khi hủy/hết hạn đơn.
          - Xét hạng tự động theo `total_spent_12m` kèm thời gian bảo lưu 180 ngày.
          - Job tri ân sinh nhật trước 3–7 ngày (phát hành voucher cá nhân idempotent),
            job đánh giá lại hạng hết bảo lưu và job hết hạn điểm theo FIFO.
"""

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal, ROUND_FLOOR, ROUND_HALF_UP
import hashlib
import logging
from math import ceil
from typing import Any, Dict, List, Optional, Tuple
from uuid import UUID

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.deps import Actor
from app.core.exceptions import AppError
from app.models.coupon import Coupon
from app.models.loyalty import LoyaltyPointLedger
from app.models.order import Customer, Order
from app.repositories.coupon_repository import CouponRepository
from app.repositories.loyalty_repository import LoyaltyRepository
from app.schemas.loyalty import (
    BirthdayVoucherGrantItem,
    BirthdayVoucherJobResponse,
    CustomerLoyaltySummaryResponse,
    LoyaltyAdjustRequest,
    LoyaltyEnrollRequest,
    LoyaltyLedgerEntryResponse,
    LoyaltyLedgerListResponse,
    LoyaltyTiersConfigResponse,
    PointExpiryJobResponse,
    TierBenefitResponse,
    TierEvaluationJobResponse,
)

logger = logging.getLogger("order-service.loyalty")

TWO_PLACES = Decimal("0.01")
ZERO_MONEY = Decimal("0.00")

TIER_ORDER: List[str] = ["STANDARD", "SILVER", "GOLD", "VIP"]
TIER_RANK: Dict[str, int] = {tier: idx for idx, tier in enumerate(TIER_ORDER)}


@dataclass(frozen=True)
class TierRule:
    """Quy tắc cấu hình cố định cho từng hạng thành viên (không dùng float)."""

    tier: str
    display_name: str
    min_spent_12m: Decimal
    point_multiplier: Decimal
    tier_discount_percent: Decimal
    freeship_min_order: Optional[Decimal]
    always_freeship: bool
    can_preorder_seasonal: bool
    birthday_discount_percent: Decimal
    birthday_max_discount: Decimal
    perks_summary: Tuple[str, ...]


def _utc_now() -> datetime:
    """Trả về thời điểm hiện tại theo UTC."""
    return datetime.now(timezone.utc)


def _ensure_utc(dt: Optional[datetime]) -> Optional[datetime]:
    """Chuẩn hóa datetime (tránh lỗi so sánh naive/aware khi chạy SQLite test)."""
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _q2(amount: Decimal) -> Decimal:
    """Làm tròn tiền tệ VNĐ chính xác 2 chữ số thập phân (NUMERIC(14,2))."""
    return Decimal(amount).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)


def build_tier_rules() -> Dict[str, TierRule]:
    """Khởi tạo bảng quy tắc 4 hạng thành viên dựa trên cấu hình môi trường."""
    silver_min = _q2(Decimal(settings.LOYALTY_SILVER_THRESHOLD))
    gold_min = _q2(Decimal(settings.LOYALTY_GOLD_THRESHOLD))
    vip_min = _q2(Decimal(settings.LOYALTY_VIP_THRESHOLD))

    return {
        "STANDARD": TierRule(
            tier="STANDARD",
            display_name="Thành viên Tiêu chuẩn",
            min_spent_12m=Decimal("0.00"),
            point_multiplier=Decimal("1.00"),
            tier_discount_percent=Decimal("0.00"),
            freeship_min_order=None,
            always_freeship=False,
            can_preorder_seasonal=False,
            birthday_discount_percent=Decimal("5.00"),
            birthday_max_discount=Decimal("30000.00"),
            perks_summary=(
                "Tích 1 điểm cho mỗi 10.000₫ chi tiêu (hệ số x1.0)",
                "Quy đổi 1 điểm = 1.000₫ cho các đơn hàng tiếp theo",
                "Tặng voucher sinh nhật giảm 5% (tối đa 30.000₫)",
            ),
        ),
        "SILVER": TierRule(
            tier="SILVER",
            display_name="Thành viên Bạc",
            min_spent_12m=silver_min,
            point_multiplier=Decimal("1.10"),
            tier_discount_percent=Decimal("2.00"),
            freeship_min_order=Decimal("300000.00"),
            always_freeship=False,
            can_preorder_seasonal=False,
            birthday_discount_percent=Decimal("10.00"),
            birthday_max_discount=Decimal("50000.00"),
            perks_summary=(
                "Tích điểm nhân hệ số x1.1",
                "Giảm cố định 2% mọi đơn hàng (cộng dồn với mã khuyến mãi)",
                "Miễn phí giao hàng cho đơn từ 300.000₫",
                "Tặng voucher sinh nhật giảm 10% (tối đa 50.000₫)",
            ),
        ),
        "GOLD": TierRule(
            tier="GOLD",
            display_name="Thành viên Vàng",
            min_spent_12m=gold_min,
            point_multiplier=Decimal("1.25"),
            tier_discount_percent=Decimal("5.00"),
            freeship_min_order=Decimal("150000.00"),
            always_freeship=False,
            can_preorder_seasonal=True,
            birthday_discount_percent=Decimal("12.00"),
            birthday_max_discount=Decimal("100000.00"),
            perks_summary=(
                "Tích điểm nhân hệ số x1.25",
                "Giảm cố định 5% mọi đơn hàng (cộng dồn với mã khuyến mãi)",
                "Miễn phí giao hàng cho đơn từ 150.000₫",
                "Quyền đặt trước trái cây nhập khẩu theo mùa",
                "Tặng voucher sinh nhật giảm 12% (tối đa 100.000₫)",
            ),
        ),
        "VIP": TierRule(
            tier="VIP",
            display_name="Thành viên VIP",
            min_spent_12m=vip_min,
            point_multiplier=Decimal("1.50"),
            tier_discount_percent=Decimal("8.00"),
            freeship_min_order=Decimal("0.00"),
            always_freeship=True,
            can_preorder_seasonal=True,
            birthday_discount_percent=Decimal("15.00"),
            birthday_max_discount=Decimal("200000.00"),
            perks_summary=(
                "Tích điểm nhân hệ số x1.5",
                "Giảm cố định 8% mọi đơn hàng (cộng dồn với mã khuyến mãi)",
                "Miễn phí giao hàng cho mọi đơn hàng",
                "Đặc quyền ưu tiên đặt trước trái cây nhập khẩu cao cấp theo mùa",
                "Tặng voucher sinh nhật giảm 15% (tối đa 200.000₫)",
            ),
        ),
    }


def _safe_birthday_in_year(dob: date, year: int) -> date:
    """Xử lý an toàn ngày sinh 29/02 trong các năm không nhuận (chuyển về 28/02)."""
    try:
        return date(year, dob.month, dob.day)
    except ValueError:
        return date(year, 2, 28)


def _next_birthday_occurrence(dob: date, ref_date: date) -> date:
    """Tính ngày sinh nhật sắp tới gần nhất kể từ `ref_date` (xử lý chuẩn vắt qua năm mới)."""
    candidate = _safe_birthday_in_year(dob, ref_date.year)
    if candidate < ref_date:
        candidate = _safe_birthday_in_year(dob, ref_date.year + 1)
    return candidate


class LoyaltyService:
    """Dịch vụ quản lý thành viên thân thiết, điểm tích lũy, phân hạng VIP và tri ân."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.repo = LoyaltyRepository(session)
        self.coupon_repo = CouponRepository(session)

    # =========================================================================
    # 1. CẤU HÌNH QUYỀN LỢI & TÍNH TOÁN ƯU ĐÃI HẠNG
    # =========================================================================
    @staticmethod
    def _to_tier_benefit_dto(rule: TierRule) -> TierBenefitResponse:
        return TierBenefitResponse(
            tier=rule.tier,  # type: ignore[arg-type]
            display_name=rule.display_name,
            min_spent_12m=rule.min_spent_12m,
            point_multiplier=rule.point_multiplier,
            tier_discount_percent=rule.tier_discount_percent,
            freeship_min_order=rule.freeship_min_order,
            always_freeship=rule.always_freeship,
            can_preorder_seasonal=rule.can_preorder_seasonal,
            birthday_discount_percent=rule.birthday_discount_percent,
            birthday_max_discount=rule.birthday_max_discount,
            perks_summary=list(rule.perks_summary),
        )

    def get_tiers_config(self) -> LoyaltyTiersConfigResponse:
        """Trả về bảng quy tắc chương trình khách hàng thân thiết công khai."""
        rules = build_tier_rules()
        return LoyaltyTiersConfigResponse(
            vnd_per_point=settings.LOYALTY_VND_PER_POINT,
            point_value_vnd=settings.LOYALTY_POINT_VALUE_VND,
            max_redeem_percent=settings.LOYALTY_MAX_REDEEM_PERCENT,
            point_ttl_days=settings.LOYALTY_POINT_TTL_DAYS,
            tier_window_days=settings.LOYALTY_TIER_WINDOW_DAYS,
            tier_retention_days=settings.LOYALTY_TIER_RETENTION_DAYS,
            birthday_advance_min_days=settings.BIRTHDAY_VOUCHER_MIN_DAYS_AHEAD,
            birthday_advance_max_days=settings.BIRTHDAY_VOUCHER_MAX_DAYS_AHEAD,
            tiers=[self._to_tier_benefit_dto(rules[t]) for t in TIER_ORDER],
        )

    @staticmethod
    def get_tier_rule(tier: str) -> TierRule:
        """Lấy quy tắc cho một mã hạng cụ thể (mặc định STANDARD nếu lạ)."""
        rules = build_tier_rules()
        return rules.get((tier or "STANDARD").upper(), rules["STANDARD"])

    @staticmethod
    def determine_tier_for_spent(total_spent_12m: Decimal) -> str:
        """Xác định hạng tương ứng với tổng chi tiêu 12 tháng gần nhất."""
        rules = build_tier_rules()
        if total_spent_12m >= rules["VIP"].min_spent_12m:
            return "VIP"
        if total_spent_12m >= rules["GOLD"].min_spent_12m:
            return "GOLD"
        if total_spent_12m >= rules["SILVER"].min_spent_12m:
            return "SILVER"
        return "STANDARD"

    def calculate_tier_perks(
        self,
        customer: Optional[Customer],
        subtotal: Decimal,
        shipping_fee: Decimal,
    ) -> Tuple[Decimal, Decimal, bool]:
        """
        Tính ưu đãi tự động theo hạng cho khách hàng ĐÃ ĐĂNG KÝ THÀNH VIÊN:
        Trả về `(tier_discount_amount, effective_shipping_fee, tier_freeship_applied)`.
        Khách chưa tham gia thành viên (`is_loyalty_member=False`) không được áp ưu đãi hạng.
        """
        if customer is None or not customer.is_loyalty_member:
            return ZERO_MONEY, _q2(shipping_fee), False

        rule = self.get_tier_rule(customer.tier)
        tier_discount = ZERO_MONEY
        if rule.tier_discount_percent > ZERO_MONEY and subtotal > ZERO_MONEY:
            tier_discount = _q2(
                subtotal * rule.tier_discount_percent / Decimal("100")
            )

        tier_freeship = False
        effective_shipping = _q2(shipping_fee)
        if effective_shipping > ZERO_MONEY:
            if rule.always_freeship or (
                rule.freeship_min_order is not None
                and subtotal >= rule.freeship_min_order
            ):
                effective_shipping = ZERO_MONEY
                tier_freeship = True

        return tier_discount, effective_shipping, tier_freeship

    def calculate_points_to_earn(
        self,
        customer: Optional[Customer],
        eligible_merchandise_amount: Decimal,
    ) -> int:
        """
        Tính số điểm sẽ cộng cho đơn hàng đã thanh toán.
        Chỉ cộng điểm khi `customer.is_loyalty_member == True`.
        """
        if customer is None or not customer.is_loyalty_member:
            return 0
        if eligible_merchandise_amount <= ZERO_MONEY:
            return 0
        divisor = Decimal(max(1, settings.LOYALTY_VND_PER_POINT))
        rule = self.get_tier_rule(customer.tier)
        raw_points = (eligible_merchandise_amount / divisor) * rule.point_multiplier
        return int(raw_points.to_integral_value(rounding=ROUND_FLOOR))

    def validate_points_redemption(
        self,
        customer: Optional[Customer],
        points_to_redeem: int,
        subtotal: Decimal,
    ) -> Decimal:
        """
        Kiểm tra điều kiện đổi điểm giảm giá (`REDEEM`) và trả về số tiền giảm tương ứng.
        """
        if points_to_redeem <= 0:
            return ZERO_MONEY

        if customer is None or not customer.is_loyalty_member:
            raise AppError(
                status_code=400,
                code="LOYALTY_MEMBERSHIP_REQUIRED",
                message="Khách hàng chưa đăng ký thành viên thân thiết nên không thể quy đổi điểm.",
            )

        if points_to_redeem > customer.loyalty_points:
            raise AppError(
                status_code=400,
                code="INSUFFICIENT_LOYALTY_POINTS",
                message=(
                    f"Số điểm hiện có ({customer.loyalty_points} điểm) không đủ "
                    f"để quy đổi {points_to_redeem} điểm."
                ),
                details={
                    "available_points": customer.loyalty_points,
                    "requested_points": points_to_redeem,
                },
            )

        discount_vnd = _q2(
            Decimal(points_to_redeem) * Decimal(settings.LOYALTY_POINT_VALUE_VND)
        )
        max_allowed = _q2(
            subtotal * Decimal(settings.LOYALTY_MAX_REDEEM_PERCENT) / Decimal("100")
        )
        if discount_vnd > max_allowed:
            max_points = int(
                (max_allowed / Decimal(max(1, settings.LOYALTY_POINT_VALUE_VND))).to_integral_value(
                    rounding=ROUND_FLOOR
                )
            )
            raise AppError(
                status_code=400,
                code="POINTS_REDEEM_LIMIT_EXCEEDED",
                message=(
                    f"Chỉ được đổi tối đa {settings.LOYALTY_MAX_REDEEM_PERCENT}% giá trị hàng hóa "
                    f"(tối đa {max_points} điểm ~ {max_allowed:,.0f}₫)."
                ),
                details={
                    "max_redeem_points": max_points,
                    "max_redeem_amount": f"{max_allowed:.2f}",
                },
            )
        return discount_vnd

    # =========================================================================
    # 2. HỒ SƠ THÀNH VIÊN, ĐĂNG KÝ THÀNH VIÊN & SỔ CÁI ĐIỂM (API READ/WRITE)
    # =========================================================================
    def _build_customer_loyalty_summary(
        self, customer: Customer
    ) -> CustomerLoyaltySummaryResponse:
        now = _utc_now()
        rules = build_tier_rules()
        current_rule = self.get_tier_rule(customer.tier)
        idx = TIER_RANK.get(current_rule.tier, 0)

        next_tier: Optional[str] = None
        next_tier_name: Optional[str] = None
        amount_to_next = ZERO_MONEY
        progress_percent = 100

        if idx + 1 < len(TIER_ORDER):
            next_tier = TIER_ORDER[idx + 1]
            next_rule = rules[next_tier]
            next_tier_name = next_rule.display_name
            spent = _q2(customer.total_spent_12m)
            amount_to_next = max(ZERO_MONEY, _q2(next_rule.min_spent_12m - spent))
            span = next_rule.min_spent_12m - current_rule.min_spent_12m
            if span > ZERO_MONEY:
                pct = ((spent - current_rule.min_spent_12m) / span) * Decimal("100")
                progress_percent = max(0, min(100, int(pct.to_integral_value(rounding=ROUND_FLOOR))))
            else:
                progress_percent = 0

        expires_at = _ensure_utc(customer.tier_expires_at)
        is_protected = (
            customer.is_loyalty_member
            and customer.tier != "STANDARD"
            and expires_at is not None
            and now < expires_at
        )

        return CustomerLoyaltySummaryResponse(
            customer_id=customer.id,
            full_name=customer.full_name,
            phone=customer.phone,
            date_of_birth=customer.date_of_birth,
            is_loyalty_member=customer.is_loyalty_member,
            loyalty_enrolled_at=customer.loyalty_enrolled_at,
            tier=current_rule.tier,  # type: ignore[arg-type]
            tier_display_name=current_rule.display_name,
            loyalty_points=customer.loyalty_points,
            points_value_vnd=_q2(
                Decimal(customer.loyalty_points) * Decimal(settings.LOYALTY_POINT_VALUE_VND)
            ),
            total_spent_12m=_q2(customer.total_spent_12m),
            tier_updated_at=customer.tier_updated_at,
            tier_expires_at=customer.tier_expires_at,
            is_tier_protected=is_protected,
            next_tier=next_tier,  # type: ignore[arg-type]
            next_tier_display_name=next_tier_name,
            amount_to_next_tier=amount_to_next,
            progress_percent=progress_percent,
            benefits=self._to_tier_benefit_dto(current_rule),
        )

    async def _require_customer_access(
        self, customer_id: UUID, actor: Actor, *, for_update: bool = False
    ) -> Customer:
        customer = await self.repo.get_customer(customer_id, for_update=for_update)
        if not customer:
            raise AppError(
                status_code=404,
                code="CUSTOMER_NOT_FOUND",
                message=f"Không tìm thấy khách hàng {customer_id}.",
                details={"customer_id": str(customer_id)},
            )
        if actor.role == "CUSTOMER" and customer.user_id != actor.id:
            raise AppError(
                status_code=403,
                code="FORBIDDEN",
                message="Bạn chỉ được phép truy cập thông tin thành viên của chính mình.",
            )
        return customer

    async def get_customer_loyalty_summary(
        self, customer_id: UUID, actor: Actor
    ) -> CustomerLoyaltySummaryResponse:
        """Xem tổng quan điểm, hạng VIP, bảo lưu và tiến độ lên hạng của khách hàng."""
        customer = await self._require_customer_access(customer_id, actor)
        return self._build_customer_loyalty_summary(customer)

    async def get_my_loyalty_summary(
        self, actor: Actor
    ) -> CustomerLoyaltySummaryResponse:
        """Khách hàng online xem hồ sơ thành viên thân thiết của chính mình (tự tạo hồ sơ nếu chưa có)."""
        customer = await self.repo.get_customer_by_user_id(actor.id)
        if not customer:
            customer = Customer(
                user_id=actor.id,
                full_name="Khách hàng trực tuyến",
                is_loyalty_member=False,
            )
            self.session.add(customer)
            await self.session.commit()
            await self.session.refresh(customer)
        return self._build_customer_loyalty_summary(customer)

    async def enroll_customer(
        self,
        customer_id: UUID,
        payload: LoyaltyEnrollRequest,
        actor: Actor,
    ) -> CustomerLoyaltySummaryResponse:
        """Xác nhận khách hàng đồng ý đăng ký tham gia chương trình thành viên tích điểm."""
        customer = await self._require_customer_access(
            customer_id, actor, for_update=True
        )
        now = _utc_now()
        if not customer.is_loyalty_member:
            customer.is_loyalty_member = True
            customer.loyalty_enrolled_at = now
        if payload.date_of_birth is not None:
            customer.date_of_birth = payload.date_of_birth
        customer.updated_at = now
        await self.session.commit()
        await self.session.refresh(customer)
        return self._build_customer_loyalty_summary(customer)

    async def enroll_me(
        self, payload: LoyaltyEnrollRequest, actor: Actor
    ) -> CustomerLoyaltySummaryResponse:
        """Khách hàng online tự đăng ký tham gia thành viên thân thiết."""
        customer = await self.repo.get_customer_by_user_id(actor.id, for_update=True)
        now = _utc_now()
        if not customer:
            customer = Customer(
                user_id=actor.id,
                full_name="Khách hàng trực tuyến",
                is_loyalty_member=True,
                loyalty_enrolled_at=now,
                date_of_birth=payload.date_of_birth,
            )
            self.session.add(customer)
        else:
            if not customer.is_loyalty_member:
                customer.is_loyalty_member = True
                customer.loyalty_enrolled_at = now
            if payload.date_of_birth is not None:
                customer.date_of_birth = payload.date_of_birth
            customer.updated_at = now

        await self.session.commit()
        await self.session.refresh(customer)
        return self._build_customer_loyalty_summary(customer)

    async def list_customer_ledger(
        self,
        customer_id: UUID,
        actor: Actor,
        *,
        entry_type: Optional[str] = None,
        page: int = 1,
        limit: int = 20,
    ) -> LoyaltyLedgerListResponse:
        """Xem lịch sử sổ cái điểm của khách hàng (phân trang, lọc theo loại giao dịch)."""
        await self._require_customer_access(customer_id, actor)
        entries, total = await self.repo.list_ledger_entries(
            customer_id, entry_type=entry_type, page=page, limit=limit
        )
        pages = ceil(total / limit) if total > 0 and limit > 0 else 0
        return LoyaltyLedgerListResponse(
            items=[LoyaltyLedgerEntryResponse.model_validate(e) for e in entries],
            total=total,
            page=page,
            limit=limit,
            pages=pages,
        )

    async def adjust_points_manual(
        self,
        customer_id: UUID,
        payload: LoyaltyAdjustRequest,
        actor: Actor,
    ) -> LoyaltyLedgerEntryResponse:
        """Cộng điểm thưởng (BONUS) hoặc điều chỉnh điểm thủ công bởi MANAGER/ADMIN (idempotent)."""
        existing = await self.repo.get_ledger_by_idempotency_key(payload.idempotency_key)
        if existing is not None:
            if existing.customer_id != customer_id:
                raise AppError(
                    status_code=409,
                    code="IDEMPOTENCY_KEY_CONFLICT",
                    message="Idempotency key đã được sử dụng cho khách hàng khác.",
                )
            return LoyaltyLedgerEntryResponse.model_validate(existing)

        customer = await self._require_customer_access(
            customer_id, actor, for_update=True
        )
        if not customer.is_loyalty_member:
            raise AppError(
                status_code=400,
                code="LOYALTY_MEMBERSHIP_REQUIRED",
                message="Khách hàng chưa đăng ký tham gia thành viên thân thiết.",
            )

        now = _utc_now()
        if payload.entry_type == "BONUS":
            delta = payload.points
            new_balance = customer.loyalty_points + delta
            remaining = delta
            expires_at = now + timedelta(days=settings.LOYALTY_POINT_TTL_DAYS)
        else:
            if customer.loyalty_points < payload.points:
                raise AppError(
                    status_code=400,
                    code="INSUFFICIENT_LOYALTY_POINTS",
                    message="Số dư điểm hiện tại của khách hàng không đủ để trừ.",
                )
            delta = -payload.points
            new_balance = customer.loyalty_points - payload.points
            remaining = None
            expires_at = None
            await self._consume_fifo_remaining_points(customer.id, payload.points)

        customer.loyalty_points = new_balance
        customer.updated_at = now
        entry = LoyaltyPointLedger(
            customer_id=customer.id,
            order_id=None,
            entry_type=payload.entry_type,
            points_delta=delta,
            remaining_points=remaining,
            balance_after=new_balance,
            idempotency_key=payload.idempotency_key,
            expires_at=expires_at,
            note=payload.note,
            created_by_user_id=actor.id,
            created_at=now,
        )
        self.repo.add_ledger_entry(entry)
        await self.session.commit()
        await self.session.refresh(entry)
        return LoyaltyLedgerEntryResponse.model_validate(entry)

    # =========================================================================
    # 3. TÍCH ĐIỂM, ĐỔI ĐIỂM, HOÀN ĐIỂM & THU HỒI THEO VÒNG ĐỜI ĐƠN (IN-TX)
    # =========================================================================
    async def _consume_fifo_remaining_points(
        self, customer_id: UUID, points_to_consume: int
    ) -> None:
        """Giảm `remaining_points` theo thứ tự FIFO trên các dòng `EARN`/`BONUS` còn hạn."""
        left = points_to_consume
        if left <= 0:
            return
        positive_entries = await self.repo.list_positive_remaining_entries_fifo(
            customer_id
        )
        for item in positive_entries:
            if left <= 0:
                break
            avail = item.remaining_points or 0
            take = min(avail, left)
            item.remaining_points = avail - take
            left -= take

    async def redeem_points_in_tx(
        self,
        *,
        customer_id: UUID,
        order_id: UUID,
        points_to_redeem: int,
        subtotal: Decimal,
        actor_id: Optional[UUID],
        now: datetime,
    ) -> Decimal:
        """
        Trừ điểm đổi giảm giá (`REDEEM`) bên trong transaction tạo đơn (chưa commit).
        Chống trừ 2 lần bằng `idempotency_key = f"redeem:{order_id}"`.
        """
        if points_to_redeem <= 0:
            return ZERO_MONEY

        idem_key = f"redeem:{order_id}"
        existing = await self.repo.get_ledger_by_idempotency_key(idem_key)
        if existing is not None:
            return _q2(
                Decimal(abs(existing.points_delta))
                * Decimal(settings.LOYALTY_POINT_VALUE_VND)
            )

        customer = await self.repo.get_customer(customer_id, for_update=True)
        discount_vnd = self.validate_points_redemption(customer, points_to_redeem, subtotal)
        assert customer is not None

        await self._consume_fifo_remaining_points(customer.id, points_to_redeem)
        customer.loyalty_points -= points_to_redeem
        customer.updated_at = now

        entry = LoyaltyPointLedger(
            customer_id=customer.id,
            order_id=order_id,
            entry_type="REDEEM",
            points_delta=-points_to_redeem,
            remaining_points=None,
            balance_after=customer.loyalty_points,
            idempotency_key=idem_key,
            expires_at=None,
            note=f"Quy đổi {points_to_redeem} điểm giảm {discount_vnd:,.0f}₫ cho đơn hàng",
            created_by_user_id=actor_id,
            created_at=now,
        )
        self.repo.add_ledger_entry(entry)
        return discount_vnd

    async def restore_redeemed_points_in_tx(
        self,
        *,
        order: Order,
        reason: str,
        actor_id: Optional[UUID],
        key_prefix: str,
        now: datetime,
    ) -> int:
        """
        Hoàn lại số điểm khách đã quy đổi (`points_redeemed`) khi đơn hủy/hết hạn/thất bại/hoàn tiền.
        Idempotent qua `idempotency_key = f"{key_prefix}:{order.id}"`.
        """
        if not order.customer_id or order.points_redeemed <= 0:
            return 0

        idem_key = f"{key_prefix}:{order.id}"
        existing = await self.repo.get_ledger_by_idempotency_key(idem_key)
        if existing is not None:
            return 0

        customer = await self.repo.get_customer(order.customer_id, for_update=True)
        if not customer:
            return 0

        pts = order.points_redeemed
        customer.loyalty_points += pts
        customer.updated_at = now

        entry = LoyaltyPointLedger(
            customer_id=customer.id,
            order_id=order.id,
            entry_type="BONUS",
            points_delta=pts,
            remaining_points=pts,
            balance_after=customer.loyalty_points,
            idempotency_key=idem_key,
            expires_at=now + timedelta(days=settings.LOYALTY_POINT_TTL_DAYS),
            note=f"Hoàn {pts} điểm quy đổi từ đơn {order.order_code}: {reason}",
            created_by_user_id=actor_id,
            created_at=now,
        )
        self.repo.add_ledger_entry(entry)
        return pts

    async def _recalculate_spent_and_tier_in_tx(
        self,
        customer: Customer,
        now: datetime,
        *,
        allow_downgrade_if_expired: bool = True,
    ) -> Tuple[str, str]:
        """
        Tính lại `total_spent_12m` từ bảng `orders` và cập nhật hạng thành viên tôn trọng
        thời gian bảo lưu `tier_expires_at` (180 ngày). Trả về `(old_tier, new_tier)`.
        """
        old_tier = customer.tier
        window_start = now - timedelta(days=settings.LOYALTY_TIER_WINDOW_DAYS)
        spent_12m = _q2(
            await self.repo.calculate_customer_spent_since(customer.id, window_start)
        )
        customer.total_spent_12m = spent_12m

        if not customer.is_loyalty_member:
            return old_tier, old_tier

        qualified_tier = self.determine_tier_for_spent(spent_12m)
        current_rank = TIER_RANK.get(old_tier, 0)
        qualified_rank = TIER_RANK.get(qualified_tier, 0)
        retention_deadline = now + timedelta(days=settings.LOYALTY_TIER_RETENTION_DAYS)
        current_expires = _ensure_utc(customer.tier_expires_at)

        if qualified_rank > current_rank:
            # Nâng hạng ngay lập tức và cấp mới thời gian bảo lưu 180 ngày
            customer.tier = qualified_tier
            customer.tier_updated_at = now
            customer.tier_expires_at = retention_deadline
        elif qualified_rank == current_rank and qualified_rank > 0:
            # Đạt mức duy trì hạng hiện tại -> gia hạn bảo lưu nếu mốc mới xa hơn
            if current_expires is None or retention_deadline > current_expires:
                customer.tier_expires_at = retention_deadline
        elif qualified_rank < current_rank and allow_downgrade_if_expired:
            # Chỉ hạ hạng nếu đã hết thời gian bảo lưu hạng
            if current_expires is None or now >= current_expires:
                customer.tier = qualified_tier
                customer.tier_updated_at = now
                customer.tier_expires_at = (
                    retention_deadline if qualified_rank > 0 else None
                )

        customer.updated_at = now
        return old_tier, customer.tier

    async def earn_points_and_update_tier_in_tx(
        self,
        *,
        order: Order,
        actor_id: Optional[UUID],
        now: datetime,
    ) -> int:
        """
        Cộng điểm (`EARN`) và xét nâng/gia hạn hạng khi đơn chuyển `PAID`.
        - Chỉ áp dụng cho khách hàng có `is_loyalty_member = True`.
        - Idempotent 100% qua `idempotency_key = f"earn:{order.id}"`.
        """
        if not order.customer_id:
            return 0

        customer = await self.repo.get_customer(order.customer_id, for_update=True)
        if not customer or not customer.is_loyalty_member:
            return 0

        # Đảm bảo trạng thái PAID của order đã flush vào DB trước khi SUM total_spent_12m
        await self.session.flush()

        idem_key = f"earn:{order.id}"
        existing = await self.repo.get_ledger_by_idempotency_key(idem_key)
        earned_points = 0

        if existing is None:
            eligible_merch = max(ZERO_MONEY, _q2(order.subtotal - order.discount_amount))
            earned_points = self.calculate_points_to_earn(customer, eligible_merch)
            if earned_points > 0:
                customer.loyalty_points += earned_points
                order.points_earned = earned_points
                rule = self.get_tier_rule(customer.tier)
                entry = LoyaltyPointLedger(
                    customer_id=customer.id,
                    order_id=order.id,
                    entry_type="EARN",
                    points_delta=earned_points,
                    remaining_points=earned_points,
                    balance_after=customer.loyalty_points,
                    idempotency_key=idem_key,
                    expires_at=now + timedelta(days=settings.LOYALTY_POINT_TTL_DAYS),
                    note=(
                        f"Tích điểm đơn {order.order_code} "
                        f"(hạng {customer.tier}, hệ số x{rule.point_multiplier})"
                    ),
                    created_by_user_id=actor_id,
                    created_at=now,
                )
                self.repo.add_ledger_entry(entry)
        else:
            earned_points = existing.points_delta
            order.points_earned = earned_points

        # Luôn tính lại tổng chi tiêu 12 tháng & nâng/gia hạn hạng (không tụt hạng khi vừa thanh toán)
        await self._recalculate_spent_and_tier_in_tx(
            customer, now, allow_downgrade_if_expired=False
        )
        return earned_points

    async def reapply_redeemed_points_in_tx(
        self,
        *,
        order: Order,
        actor_id: Optional[UUID],
        now: datetime,
    ) -> Dict[str, Any]:
        """
        Trừ lại điểm đã quy đổi khi khôi phục đơn EXPIRED do thanh toán đến muộn.
        - Trừ tối đa bằng số dư hiện có của khách (`min(points_redeemed, loyalty_points)`).
        - Nếu thiếu, ghi nhận `points_shortfall` vào hồ sơ đối soát để Manager xem xét.
        - Idempotent qua `idempotency_key = f"late_redeem:{order.id}"`.
        """
        if not order.customer_id or order.points_redeemed <= 0:
            return {"requested": 0, "deducted": 0, "points_shortfall": 0}

        idem_key = f"late_redeem:{order.id}"
        existing = await self.repo.get_ledger_by_idempotency_key(idem_key)
        if existing is not None:
            deducted = abs(int(existing.points_delta))
            return {
                "requested": order.points_redeemed,
                "deducted": deducted,
                "points_shortfall": max(0, order.points_redeemed - deducted),
                "already_applied": True,
            }

        customer = await self.repo.get_customer(order.customer_id, for_update=True)
        if not customer:
            return {
                "requested": order.points_redeemed,
                "deducted": 0,
                "points_shortfall": order.points_redeemed,
            }

        deduct = min(int(order.points_redeemed), int(customer.loyalty_points))
        shortfall = int(order.points_redeemed) - deduct
        if deduct > 0:
            await self._consume_fifo_remaining_points(customer.id, deduct)
            customer.loyalty_points -= deduct
            customer.updated_at = now
            note = (
                f"Trừ lại {deduct}/{order.points_redeemed} điểm khi khôi phục đơn "
                f"{order.order_code} do thanh toán đến muộn"
            )
            if shortfall > 0:
                note += f" (thiếu {shortfall} điểm)"
            self.repo.add_ledger_entry(
                LoyaltyPointLedger(
                    customer_id=customer.id,
                    order_id=order.id,
                    entry_type="REDEEM",
                    points_delta=-deduct,
                    remaining_points=None,
                    balance_after=customer.loyalty_points,
                    idempotency_key=idem_key,
                    expires_at=None,
                    note=note,
                    created_by_user_id=actor_id,
                    created_at=now,
                )
            )
        return {
            "requested": int(order.points_redeemed),
            "deducted": deduct,
            "points_shortfall": shortfall,
        }

    async def clawback_points_on_refund_in_tx(
        self,
        *,
        order: Order,
        refund_id: UUID,
        actor_id: Optional[UUID],
        now: datetime,
    ) -> int:
        """
        Thu hồi điểm tích lũy (`REFUND_CLAWBACK`) khi đơn hàng bị hoàn tiền toàn phần:
        - Idempotent qua `idempotency_key = f"clawback:{order.id}"`.
        - Hoàn trả điểm đã đổi trên đơn (nếu có) và tính lại `total_spent_12m`.
        - Đảm bảo số dư `customers.loyalty_points >= 0` (chặn vi phạm CHECK constraint).
        """
        if not order.customer_id:
            return 0

        customer = await self.repo.get_customer(order.customer_id, for_update=True)
        if not customer:
            return 0

        await self.session.flush()

        # 1. Hoàn lại điểm khách đã đổi trên đơn (nếu có) trước khi thu hồi điểm đã tích
        if order.points_redeemed > 0:
            await self.restore_redeemed_points_in_tx(
                order=order,
                reason=f"Hoàn tiền đơn hàng (refund_id={refund_id})",
                actor_id=actor_id,
                key_prefix="refund_restore",
                now=now,
            )

        # 2. Thu hồi điểm đã tích của đơn này
        clawed_back = 0
        idem_key = f"clawback:{order.id}"
        existing_clawback = await self.repo.get_ledger_by_idempotency_key(idem_key)
        if existing_clawback is None:
            earn_entry = await self.repo.get_earn_entry_for_order(order.id)
            if earn_entry is not None and earn_entry.points_delta > 0:
                target_clawback = earn_entry.points_delta
                actual_clawback = min(customer.loyalty_points, target_clawback)
                if actual_clawback > 0:
                    # Trừ remaining_points của chính dòng EARN này trước, phần dư trừ FIFO
                    earn_rem = earn_entry.remaining_points or 0
                    take_from_earn = min(earn_rem, actual_clawback)
                    earn_entry.remaining_points = earn_rem - take_from_earn
                    extra_needed = actual_clawback - take_from_earn
                    if extra_needed > 0:
                        await self._consume_fifo_remaining_points(
                            customer.id, extra_needed
                        )

                    customer.loyalty_points -= actual_clawback
                    customer.updated_at = now
                    clawed_back = actual_clawback

                    shortfall_note = ""
                    if actual_clawback < target_clawback:
                        shortfall_note = (
                            f" (đã thu tối đa theo số dư hiện có; thiếu "
                            f"{target_clawback - actual_clawback} điểm đã sử dụng trước đó)"
                        )
                    entry = LoyaltyPointLedger(
                        customer_id=customer.id,
                        order_id=order.id,
                        entry_type="REFUND_CLAWBACK",
                        points_delta=-actual_clawback,
                        remaining_points=None,
                        balance_after=customer.loyalty_points,
                        idempotency_key=idem_key,
                        expires_at=None,
                        note=(
                            f"Thu hồi điểm do hoàn tiền đơn {order.order_code} "
                            f"(refund_id={refund_id}){shortfall_note}"
                        ),
                        created_by_user_id=actor_id,
                        created_at=now,
                    )
                    self.repo.add_ledger_entry(entry)

        # 3. Tính lại chi tiêu 12 tháng (đơn REFUNDED đã bị loại) — vẫn tôn trọng bảo lưu hạng
        await self._recalculate_spent_and_tier_in_tx(
            customer, now, allow_downgrade_if_expired=True
        )
        return clawed_back

    # =========================================================================
    # 4. CÁC TÁC VỤ ĐỊNH KỲ: TRI ÂN SINH NHẬT, XÉT HẠNG & HẾT HẠN ĐIỂM
    # =========================================================================
    async def run_birthday_voucher_job(
        self,
        *,
        target_date: Optional[date] = None,
        actor_id: Optional[UUID] = None,
    ) -> BirthdayVoucherJobResponse:
        """
        Quét toàn bộ thành viên thân thiết (`is_loyalty_member=True`) có ngày sinh
        trong khoảng 3–7 ngày tới (cấu hình được) và phát hành voucher sinh nhật cá nhân.
        Idempotent 100% theo `auto_grant_key = f"birthday:{customer.id}:{birthday.year}"`.
        """
        now = _utc_now()
        ref_date = target_date or now.date()
        min_ahead = settings.BIRTHDAY_VOUCHER_MIN_DAYS_AHEAD
        max_ahead = settings.BIRTHDAY_VOUCHER_MAX_DAYS_AHEAD

        members = await self.repo.list_loyalty_members_with_birthday()
        granted: List[BirthdayVoucherGrantItem] = []

        for customer in members:
            if customer.date_of_birth is None:
                continue
            next_bday = _next_birthday_occurrence(customer.date_of_birth, ref_date)
            days_until = (next_bday - ref_date).days
            if not (min_ahead <= days_until <= max_ahead):
                continue

            grant_key = f"birthday:{customer.id}:{next_bday.year}"
            existing = await self.coupon_repo.get_by_auto_grant_key(grant_key)
            if existing is not None:
                continue

            rule = self.get_tier_rule(customer.tier)
            short_id = customer.id.hex[:6].upper()
            code = f"BDAY-{next_bday.year}-{short_id}"
            valid_from = datetime.combine(ref_date, time.min, tzinfo=timezone.utc)
            valid_to = datetime.combine(
                next_bday + timedelta(days=settings.BIRTHDAY_VOUCHER_VALID_AFTER_DAYS),
                time.max.replace(microsecond=0),
                tzinfo=timezone.utc,
            )

            coupon = Coupon(
                code=code,
                name=f"Quà sinh nhật thành viên {rule.display_name} ({next_bday.year})",
                description=(
                    f"Chúc mừng sinh nhật {customer.full_name}! "
                    f"Giảm {rule.birthday_discount_percent:.0f}% "
                    f"(tối đa {rule.birthday_max_discount:,.0f}₫) dành riêng cho bạn."
                ),
                discount_type="PERCENT",
                discount_value=rule.birthday_discount_percent,
                max_discount_amount=rule.birthday_max_discount,
                min_order_amount=Decimal("0.00"),
                valid_from=valid_from,
                valid_to=valid_to,
                usage_limit=1,
                used_count=0,
                per_user_limit=1,
                eligible_tiers=None,
                applicable_product_ids=None,
                channel="ALL",
                target_customer_id=customer.id,
                source_type="BIRTHDAY_AUTO",
                auto_grant_key=grant_key,
                is_active=True,
                created_by_user_id=actor_id,
            )
            try:
                async with self.session.begin_nested():
                    self.coupon_repo.add_coupon(coupon)
                    await self.session.flush()
            except IntegrityError:
                continue

            granted.append(
                BirthdayVoucherGrantItem(
                    customer_id=customer.id,
                    customer_name=customer.full_name,
                    tier=customer.tier,
                    coupon_id=coupon.id,
                    coupon_code=coupon.code,
                    discount_percent=rule.birthday_discount_percent,
                    max_discount_amount=rule.birthday_max_discount,
                    valid_to=valid_to,
                )
            )

        if granted:
            await self.session.commit()

        return BirthdayVoucherJobResponse(
            target_date=ref_date,
            scanned_members=len(members),
            granted_count=len(granted),
            granted_vouchers=granted,
        )

    async def run_tier_reevaluation_job(
        self, *, now: Optional[datetime] = None
    ) -> TierEvaluationJobResponse:
        """
        Đánh giá lại tổng chi tiêu 12 tháng và hạng của toàn bộ thành viên thân thiết:
        - Nâng hạng ngay nếu vượt ngưỡng.
        - Bảo lưu hạng nếu vẫn còn trong `tier_expires_at`.
        - Hạ hạng êm ái nếu đã hết thời hạn bảo lưu và chi tiêu 12 tháng thấp hơn ngưỡng.
        """
        eval_now = now or _utc_now()
        members = await self.repo.list_loyalty_members_for_tier_evaluation()
        upgraded = 0
        downgraded = 0
        retained = 0

        for customer in members:
            locked = await self.repo.get_customer(customer.id, for_update=True)
            if not locked:
                continue
            old_tier, new_tier = await self._recalculate_spent_and_tier_in_tx(
                locked, eval_now, allow_downgrade_if_expired=True
            )
            old_rank = TIER_RANK.get(old_tier, 0)
            new_rank = TIER_RANK.get(new_tier, 0)
            if new_rank > old_rank:
                upgraded += 1
            elif new_rank < old_rank:
                downgraded += 1
            else:
                retained += 1

        if members:
            await self.session.commit()

        return TierEvaluationJobResponse(
            evaluated_count=len(members),
            upgraded_count=upgraded,
            downgraded_count=downgraded,
            retained_count=retained,
        )

    async def run_point_expiry_job(
        self, *, now: Optional[datetime] = None, actor_id: Optional[UUID] = None
    ) -> PointExpiryJobResponse:
        """Quét và hết hạn các lô điểm `EARN`/`BONUS` đã vượt quá `expires_at` theo FIFO."""
        eval_now = now or _utc_now()
        customer_ids = await self.repo.list_customer_ids_with_expired_points(eval_now)
        affected_customers = 0
        expired_points_total = 0

        for cid in customer_ids:
            customer = await self.repo.get_customer(cid, for_update=True)
            if not customer:
                continue
            expired_entries = await self.repo.list_positive_remaining_entries_fifo(
                cid, only_expired_before=eval_now
            )
            if not expired_entries:
                continue

            total_rem = sum(e.remaining_points or 0 for e in expired_entries)
            if total_rem <= 0:
                continue

            entry_ids_sig = ",".join(sorted(str(e.id) for e in expired_entries))
            digest = hashlib.sha256(entry_ids_sig.encode("utf-8")).hexdigest()[:24]
            idem_key = f"expire:{cid}:{digest}"
            if await self.repo.get_ledger_by_idempotency_key(idem_key) is not None:
                continue

            for entry in expired_entries:
                entry.remaining_points = 0

            actual_deduct = min(customer.loyalty_points, total_rem)
            if actual_deduct <= 0:
                continue

            customer.loyalty_points -= actual_deduct
            customer.updated_at = eval_now

            expire_ledger = LoyaltyPointLedger(
                customer_id=customer.id,
                order_id=None,
                entry_type="EXPIRE",
                points_delta=-actual_deduct,
                remaining_points=None,
                balance_after=customer.loyalty_points,
                idempotency_key=idem_key,
                expires_at=None,
                note=f"Hết hạn {actual_deduct} điểm tích lũy quá thời hạn {settings.LOYALTY_POINT_TTL_DAYS} ngày",
                created_by_user_id=actor_id,
                created_at=eval_now,
            )
            self.repo.add_ledger_entry(expire_ledger)
            affected_customers += 1
            expired_points_total += actual_deduct

        if customer_ids:
            await self.session.commit()

        return PointExpiryJobResponse(
            affected_customers=affected_customers,
            expired_points_total=expired_points_total,
        )
