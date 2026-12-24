"""
Module: app.schemas.loyalty (Order Service)
Nhiệm vụ: Định nghĩa các Pydantic v2 DTOs cho phân hệ Khách hàng thân thiết, phân hạng VIP,
          sổ cái điểm (`loyalty_point_ledger`) và tác vụ tri ân định kỳ (voucher sinh nhật,
          đánh giá bảo lưu hạng, hết hạn điểm).
          Tuân thủ NFR-K04: Dùng `Decimal` cho tiền tệ/hệ số, tuyệt đối không dùng `float`.
"""

from datetime import date, datetime
from decimal import Decimal
from typing import List, Literal, Optional
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

LoyaltyEntryTypeLiteral = Literal[
    "EARN", "REDEEM", "BONUS", "EXPIRE", "REFUND_CLAWBACK"
]
ManualAdjustTypeLiteral = Literal["BONUS", "REDEEM", "EXPIRE"]
TierCodeLiteral = Literal["STANDARD", "SILVER", "GOLD", "VIP"]


class TierBenefitResponse(BaseModel):
    """Cấu hình quyền lợi và ngưỡng chi tiêu của một hạng thành viên."""

    tier: TierCodeLiteral
    display_name: str
    min_spent_12m: Decimal = Field(..., max_digits=14, decimal_places=2)
    point_multiplier: Decimal = Field(..., max_digits=5, decimal_places=2)
    tier_discount_percent: Decimal = Field(..., max_digits=5, decimal_places=2)
    freeship_min_order: Optional[Decimal] = Field(
        default=None, max_digits=14, decimal_places=2
    )
    always_freeship: bool = False
    can_preorder_seasonal: bool = False
    birthday_discount_percent: Decimal = Field(..., max_digits=5, decimal_places=2)
    birthday_max_discount: Decimal = Field(..., max_digits=14, decimal_places=2)
    perks_summary: List[str] = Field(default_factory=list)


class LoyaltyTiersConfigResponse(BaseModel):
    """Bảng quy chuẩn chương trình khách hàng thân thiết công khai."""

    vnd_per_point: int
    point_value_vnd: int
    max_redeem_percent: int
    point_ttl_days: int
    tier_window_days: int
    tier_retention_days: int
    birthday_advance_min_days: int
    birthday_advance_max_days: int
    tiers: List[TierBenefitResponse]


class CustomerLoyaltySummaryResponse(BaseModel):
    """Tổng quan hạng thành viên, điểm tích lũy, bảo lưu và tiến độ lên hạng của khách hàng."""

    customer_id: UUID
    full_name: str
    phone: Optional[str] = None
    date_of_birth: Optional[date] = None
    is_loyalty_member: bool
    loyalty_enrolled_at: Optional[datetime] = None
    tier: TierCodeLiteral
    tier_display_name: str
    loyalty_points: int
    points_value_vnd: Decimal = Field(..., max_digits=14, decimal_places=2)
    total_spent_12m: Decimal = Field(..., max_digits=14, decimal_places=2)
    tier_updated_at: Optional[datetime] = None
    tier_expires_at: Optional[datetime] = None
    is_tier_protected: bool
    next_tier: Optional[TierCodeLiteral] = None
    next_tier_display_name: Optional[str] = None
    amount_to_next_tier: Decimal = Field(..., max_digits=14, decimal_places=2)
    progress_percent: int
    benefits: TierBenefitResponse


class LoyaltyEnrollRequest(BaseModel):
    """Dữ liệu đăng ký tham gia chương trình thành viên thân thiết."""

    date_of_birth: Optional[date] = Field(
        default=None,
        description="Ngày sinh khách hàng (tùy chọn cập nhật cùng lúc đăng ký thành viên).",
    )


class LoyaltyLedgerEntryResponse(BaseModel):
    """Một dòng biến động trong sổ cái điểm tích lũy (`loyalty_point_ledger`)."""

    id: UUID
    customer_id: UUID
    order_id: Optional[UUID] = None
    entry_type: LoyaltyEntryTypeLiteral
    points_delta: int
    remaining_points: Optional[int] = None
    balance_after: int
    idempotency_key: str
    expires_at: Optional[datetime] = None
    note: Optional[str] = None
    created_by_user_id: Optional[UUID] = None
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class LoyaltyLedgerListResponse(BaseModel):
    """Danh sách sổ cái điểm có phân trang."""

    items: List[LoyaltyLedgerEntryResponse]
    total: int
    page: int
    limit: int
    pages: int


class LoyaltyAdjustRequest(BaseModel):
    """Yêu cầu cộng điểm thưởng (BONUS) hoặc điều chỉnh điểm thủ công bởi MANAGER/ADMIN."""

    entry_type: ManualAdjustTypeLiteral = Field(default="BONUS")
    points: int = Field(
        ...,
        gt=0,
        description="Số điểm dương cần cộng (BONUS) hoặc trừ (REDEEM/EXPIRE).",
    )
    note: str = Field(
        ...,
        min_length=1,
        max_length=500,
        description="Lý do điều chỉnh điểm (bắt buộc để kiểm toán).",
    )
    idempotency_key: str = Field(
        ...,
        min_length=1,
        max_length=120,
        description="Khóa chống ghi trùng giao dịch sổ cái.",
    )

    @field_validator("note", "idempotency_key")
    @classmethod
    def validate_non_empty(cls, value: str) -> str:
        """Chặn chuỗi chỉ chứa khoảng trắng."""
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Trường thông tin bắt buộc không được để trống.")
        return cleaned


class BirthdayVoucherGrantItem(BaseModel):
    """Thông tin một voucher sinh nhật vừa được phát hành tự động."""

    customer_id: UUID
    customer_name: str
    tier: str
    coupon_id: UUID
    coupon_code: str
    discount_percent: Decimal = Field(..., max_digits=5, decimal_places=2)
    max_discount_amount: Decimal = Field(..., max_digits=14, decimal_places=2)
    valid_to: datetime


class BirthdayVoucherJobResponse(BaseModel):
    """Kết quả chạy tác vụ quét sinh nhật & tặng voucher tri ân."""

    target_date: date
    scanned_members: int
    granted_count: int
    granted_vouchers: List[BirthdayVoucherGrantItem]


class TierEvaluationJobResponse(BaseModel):
    """Kết quả chạy tác vụ đánh giá lại hạng thành viên hết thời hạn bảo lưu."""

    evaluated_count: int
    upgraded_count: int
    downgraded_count: int
    retained_count: int


class PointExpiryJobResponse(BaseModel):
    """Kết quả chạy tác vụ hết hạn điểm tích lũy quá thời hạn."""

    affected_customers: int
    expired_points_total: int
