"""
Module: app.schemas.coupon (Order Service)
Nhiệm vụ: Định nghĩa các Pydantic v2 DTOs cho phân hệ Mã khuyến mãi (`coupons`,
          `coupon_redemptions`) và API xem trước mức giảm giá (`POST /coupons/validate`).
          Tuân thủ NFR-K04: Sử dụng `Decimal` cho toàn bộ tiền tệ/tỷ lệ giảm giá.
"""

from datetime import datetime
from decimal import Decimal
from typing import List, Literal, Optional
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

CouponDiscountTypeLiteral = Literal["PERCENT", "FIXED_AMOUNT", "FREESHIP", "COMBO"]
CouponChannelLiteral = Literal["ALL", "POS", "ONLINE"]
CouponSourceTypeLiteral = Literal["MANUAL", "BIRTHDAY_AUTO", "TIER_REWARD"]
CouponRedemptionStatusLiteral = Literal["RESERVED", "REDEEMED", "RELEASED"]
TierCodeLiteral = Literal["STANDARD", "SILVER", "GOLD", "VIP"]


class CouponCreateRequest(BaseModel):
    """Dữ liệu tạo mới mã khuyến mãi (MANAGER/ADMIN)."""

    code: str = Field(..., min_length=2, max_length=50, description="Mã voucher duy nhất.")
    name: str = Field(..., min_length=1, max_length=200, description="Tên chương trình khuyến mãi.")
    description: Optional[str] = Field(default=None, description="Mô tả chi tiết điều kiện.")
    discount_type: CouponDiscountTypeLiteral
    discount_value: Decimal = Field(
        ...,
        ge=Decimal("0"),
        max_digits=14,
        decimal_places=2,
        description="Giá trị giảm (% nếu PERCENT, VNĐ nếu FIXED_AMOUNT/COMBO/FREESHIP; 0 với FREESHIP nghĩa là miễn toàn bộ phí ship).",
    )
    max_discount_amount: Optional[Decimal] = Field(
        default=None,
        ge=Decimal("0"),
        max_digits=14,
        decimal_places=2,
        description="Trần giảm giá tối đa VNĐ (đặc biệt quan trọng với loại PERCENT).",
    )
    min_order_amount: Decimal = Field(
        default=Decimal("0.00"),
        ge=Decimal("0"),
        max_digits=14,
        decimal_places=2,
        description="Giá trị hàng hóa tối thiểu (subtotal) để áp dụng mã.",
    )
    valid_from: datetime
    valid_to: datetime
    usage_limit: Optional[int] = Field(
        default=None,
        gt=0,
        description="Tổng lượt sử dụng toàn hệ thống (null = không giới hạn).",
    )
    per_user_limit: int = Field(
        default=1,
        gt=0,
        description="Số lượt tối đa mỗi khách hàng được dùng.",
    )
    eligible_tiers: Optional[List[TierCodeLiteral]] = Field(
        default=None,
        description="Danh sách hạng thành viên được phép dùng (null = mọi khách hàng).",
    )
    applicable_product_ids: Optional[List[UUID]] = Field(
        default=None,
        description="Danh sách UUID sản phẩm áp dụng (bắt buộc với loại COMBO).",
    )
    channel: CouponChannelLiteral = Field(default="ALL")
    target_customer_id: Optional[UUID] = Field(
        default=None,
        description="Gán riêng cho một khách hàng cụ thể (voucher cá nhân).",
    )
    is_active: bool = Field(default=True)

    @field_validator("code")
    @classmethod
    def normalize_code(cls, value: str) -> str:
        """Chuẩn hóa mã khuyến mãi sang chữ in hoa không có khoảng trắng."""
        cleaned = value.strip().upper().replace(" ", "")
        if len(cleaned) < 2:
            raise ValueError("Mã khuyến mãi phải có ít nhất 2 ký tự hợp lệ.")
        return cleaned

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str) -> str:
        """Chặn tên chương trình rỗng."""
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Tên chương trình khuyến mãi không được để trống.")
        return cleaned

    @field_validator("description")
    @classmethod
    def normalize_description(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None

    @model_validator(mode="after")
    def validate_business_rules(self) -> "CouponCreateRequest":
        """Kiểm tra ràng buộc logic giữa thời gian hiệu lực, loại giảm giá và sản phẩm combo."""
        if self.valid_to <= self.valid_from:
            raise ValueError("Thời điểm hết hạn (valid_to) phải lớn hơn thời điểm bắt đầu (valid_from).")
        if self.discount_type == "PERCENT":
            if self.discount_value <= Decimal("0") or self.discount_value > Decimal("100"):
                raise ValueError("Mã giảm theo phần trăm (PERCENT) phải có discount_value trong khoảng (0, 100].")
        if self.discount_type in ("FIXED_AMOUNT", "COMBO") and self.discount_value <= Decimal("0"):
            raise ValueError(f"Mã loại {self.discount_type} phải có discount_value > 0.")
        if self.discount_type == "COMBO" and not self.applicable_product_ids:
            raise ValueError("Mã loại COMBO bắt buộc khai báo ít nhất 1 sản phẩm trong applicable_product_ids.")
        return self


class CouponUpdateRequest(BaseModel):
    """Dữ liệu cập nhật mã khuyến mãi (không ảnh hưởng hóa đơn cũ đã lưu snapshot)."""

    name: Optional[str] = Field(default=None, min_length=1, max_length=200)
    description: Optional[str] = Field(default=None)
    discount_value: Optional[Decimal] = Field(
        default=None, ge=Decimal("0"), max_digits=14, decimal_places=2
    )
    max_discount_amount: Optional[Decimal] = Field(
        default=None, ge=Decimal("0"), max_digits=14, decimal_places=2
    )
    min_order_amount: Optional[Decimal] = Field(
        default=None, ge=Decimal("0"), max_digits=14, decimal_places=2
    )
    valid_from: Optional[datetime] = None
    valid_to: Optional[datetime] = None
    usage_limit: Optional[int] = Field(default=None, gt=0)
    per_user_limit: Optional[int] = Field(default=None, gt=0)
    eligible_tiers: Optional[List[TierCodeLiteral]] = None
    applicable_product_ids: Optional[List[UUID]] = None
    channel: Optional[CouponChannelLiteral] = None
    is_active: Optional[bool] = None

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Tên chương trình khuyến mãi không được để trống.")
        return cleaned


class CouponResponse(BaseModel):
    """Thông tin một mã khuyến mãi trả về qua API."""

    id: UUID
    code: str
    name: str
    description: Optional[str] = None
    discount_type: CouponDiscountTypeLiteral
    discount_value: Decimal = Field(..., max_digits=14, decimal_places=2)
    max_discount_amount: Optional[Decimal] = Field(
        default=None, max_digits=14, decimal_places=2
    )
    min_order_amount: Decimal = Field(..., max_digits=14, decimal_places=2)
    valid_from: datetime
    valid_to: datetime
    usage_limit: Optional[int] = None
    used_count: int
    remaining_uses: Optional[int] = None
    per_user_limit: int
    eligible_tiers: Optional[List[str]] = None
    applicable_product_ids: Optional[List[str]] = None
    channel: CouponChannelLiteral
    target_customer_id: Optional[UUID] = None
    source_type: CouponSourceTypeLiteral
    is_active: bool
    created_by_user_id: Optional[UUID] = None
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class CouponRedemptionResponse(BaseModel):
    """Một bản ghi giữ/dùng/hoàn lượt mã khuyến mãi gắn với đơn hàng."""

    id: UUID
    coupon_id: UUID
    order_id: UUID
    customer_id: Optional[UUID] = None
    coupon_code_snapshot: str
    discount_amount: Decimal = Field(..., max_digits=14, decimal_places=2)
    status: CouponRedemptionStatusLiteral
    reserved_at: datetime
    redeemed_at: Optional[datetime] = None
    released_at: Optional[datetime] = None
    release_reason: Optional[str] = None

    model_config = ConfigDict(from_attributes=True)


class CouponDetailResponse(CouponResponse):
    """Chi tiết mã khuyến mãi kèm danh sách các lượt sử dụng gần nhất."""

    redemptions: List[CouponRedemptionResponse] = Field(default_factory=list)


class CouponListResponse(BaseModel):
    """Danh sách mã khuyến mãi có phân trang."""

    items: List[CouponResponse]
    total: int
    page: int
    limit: int
    pages: int


class CouponValidateItem(BaseModel):
    """Dòng sản phẩm dùng để kiểm tra & ước tính giảm giá giỏ hàng."""

    product_id: UUID
    quantity: Decimal = Field(..., gt=Decimal("0"), max_digits=10, decimal_places=3)


class CouponValidateRequest(BaseModel):
    """Yêu cầu kiểm tra hợp lệ và tính trước giảm giá cho giỏ hàng (không giữ lượt)."""

    code: Optional[str] = Field(default=None, max_length=50)
    channel: Literal["POS", "ONLINE"] = Field(default="ONLINE")
    customer_id: Optional[UUID] = None
    shipping_fee: Decimal = Field(
        default=Decimal("0.00"), ge=Decimal("0"), max_digits=14, decimal_places=2
    )
    points_to_redeem: int = Field(default=0, ge=0)
    items: List[CouponValidateItem] = Field(..., min_length=1)

    @field_validator("code")
    @classmethod
    def normalize_code(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        cleaned = value.strip().upper()
        return cleaned or None


class CouponValidateResponse(BaseModel):
    """Kết quả xem trước giảm giá mã khuyến mãi + ưu đãi hạng + đổi điểm."""

    valid: bool
    coupon_id: Optional[UUID] = None
    coupon_code: Optional[str] = None
    discount_type: Optional[CouponDiscountTypeLiteral] = None
    subtotal: Decimal = Field(..., max_digits=14, decimal_places=2)
    coupon_discount_amount: Decimal = Field(..., max_digits=14, decimal_places=2)
    tier_discount_amount: Decimal = Field(..., max_digits=14, decimal_places=2)
    points_redeemed: int = 0
    points_discount_amount: Decimal = Field(..., max_digits=14, decimal_places=2)
    original_shipping_fee: Decimal = Field(..., max_digits=14, decimal_places=2)
    effective_shipping_fee: Decimal = Field(..., max_digits=14, decimal_places=2)
    tier_freeship_applied: bool = False
    total_discount_amount: Decimal = Field(..., max_digits=14, decimal_places=2)
    estimated_total: Decimal = Field(..., max_digits=14, decimal_places=2)
    estimated_points_earned: int = 0
    message: str
