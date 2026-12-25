"""
Module: app.schemas.order (Order Service)
Nhiệm vụ: Định nghĩa các Pydantic v2 DTO (Request / Response) cho phân hệ
          Khách hàng (`customers`, `customer_addresses`), Đơn hàng (`orders`,
          `order_items`, `order_status_history`) và đồng bộ nội bộ với
          Payment Service (`mark-paid`, `mark-failed`, `mark-refunded`).
          Tuân thủ NFR-K04: Sử dụng `Decimal` cho toàn bộ tiền tệ (`NUMERIC(14,2)`)
          và khối lượng/số lượng (`NUMERIC(10,3)`), tuyệt đối không dùng `float`.
"""

from datetime import date, datetime
from decimal import Decimal
from typing import List, Literal, Optional
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

OrderChannelLiteral = Literal["POS", "ONLINE"]
CustomerTierLiteral = Literal["STANDARD", "SILVER", "GOLD", "VIP"]
OrderStatusLiteral = Literal[
    "PENDING_PAYMENT",
    "PAID",
    "PROCESSING",
    "SHIPPING",
    "COMPLETED",
    "CANCELLED",
    "EXPIRED",
]
OrderPaymentStatusLiteral = Literal["UNPAID", "PAID", "FAILED", "REFUNDED"]


# =============================================================================
# 1. SCHEMAS KHÁCH HÀNG & SỔ ĐỊA CHỈ (CUSTOMERS - FR-D04)
# =============================================================================
class CustomerAddressCreate(BaseModel):
    """Dữ liệu đầu vào khi thêm mới địa chỉ giao hàng cho khách hàng."""

    recipient_name: str = Field(
        ...,
        min_length=1,
        max_length=150,
        description="Tên người nhận hàng.",
    )
    recipient_phone: str = Field(
        ...,
        min_length=1,
        max_length=20,
        description="Số điện thoại người nhận hàng.",
    )
    address_line: str = Field(
        ...,
        min_length=1,
        description="Địa chỉ chi tiết (số nhà, đường).",
    )
    ward: Optional[str] = Field(default=None, max_length=100, description="Phường/Xã.")
    district: Optional[str] = Field(
        default=None, max_length=100, description="Quận/Huyện."
    )
    city: Optional[str] = Field(
        default=None, max_length=100, description="Tỉnh/Thành phố."
    )
    is_default: bool = Field(
        default=False,
        description="Đặt làm địa chỉ giao hàng mặc định.",
    )

    @field_validator("recipient_name", "recipient_phone", "address_line")
    @classmethod
    def validate_required_text(cls, value: str) -> str:
        """Loại bỏ khoảng trắng thừa và chặn chuỗi bắt buộc bị rỗng."""
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Trường thông tin bắt buộc không được để trống.")
        return cleaned

    @field_validator("ward", "district", "city")
    @classmethod
    def normalize_optional_location(cls, value: Optional[str]) -> Optional[str]:
        """Chuẩn hóa trường địa giới hành chính tùy chọn."""
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None


class CustomerAddressResponse(BaseModel):
    """Thông tin chi tiết một địa chỉ giao hàng trả về qua API."""

    id: UUID
    customer_id: UUID
    recipient_name: str
    recipient_phone: str
    address_line: str
    ward: Optional[str] = None
    district: Optional[str] = None
    city: Optional[str] = None
    is_default: bool
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class CustomerCreate(BaseModel):
    """Dữ liệu đầu vào khi tạo mới hồ sơ khách hàng (FR-D04)."""

    full_name: str = Field(
        ...,
        min_length=1,
        max_length=150,
        description="Họ và tên khách hàng.",
    )
    phone: Optional[str] = Field(
        default=None,
        max_length=20,
        description="Số điện thoại duy nhất của khách hàng (tùy chọn).",
    )
    email: Optional[str] = Field(
        default=None,
        max_length=255,
        description="Email nhận hóa đơn của khách hàng.",
    )
    user_id: Optional[UUID] = Field(
        default=None,
        description="UUID tài khoản Auth Service nếu khách có tài khoản online.",
    )
    date_of_birth: Optional[date] = Field(
        default=None,
        description="Ngày sinh khách hàng (dùng tặng voucher tri ân sinh nhật).",
    )
    is_loyalty_member: bool = Field(
        default=False,
        description="Khách hàng đồng ý đăng ký thành viên thân thiết để tích điểm & xét hạng VIP.",
    )

    @field_validator("full_name")
    @classmethod
    def validate_full_name(cls, value: str) -> str:
        """Loại bỏ khoảng trắng thừa và chặn họ tên khách hàng rỗng."""
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Họ tên khách hàng không được để trống.")
        return cleaned

    @field_validator("phone", "email")
    @classmethod
    def normalize_optional_contact(cls, value: Optional[str]) -> Optional[str]:
        """Chuẩn hóa SĐT/email: chuỗi chỉ có khoảng trắng sẽ thành None."""
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None


class CustomerUpdate(BaseModel):
    """Dữ liệu đầu vào khi cập nhật thông tin khách hàng (PATCH)."""

    full_name: Optional[str] = Field(
        default=None,
        min_length=1,
        max_length=150,
        description="Họ tên mới.",
    )
    phone: Optional[str] = Field(
        default=None,
        max_length=20,
        description="Số điện thoại mới (phải duy nhất nếu khác null).",
    )
    email: Optional[str] = Field(
        default=None,
        max_length=255,
        description="Email mới.",
    )
    date_of_birth: Optional[date] = Field(
        default=None,
        description="Ngày sinh khách hàng (YYYY-MM-DD).",
    )
    is_loyalty_member: Optional[bool] = Field(
        default=None,
        description="Bật/tắt trạng thái đồng ý tham gia chương trình thành viên tích điểm.",
    )

    @field_validator("full_name")
    @classmethod
    def validate_full_name(cls, value: Optional[str]) -> Optional[str]:
        """Chặn cập nhật họ tên thành chuỗi rỗng."""
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Họ tên khách hàng không được để trống.")
        return cleaned

    @field_validator("phone", "email")
    @classmethod
    def normalize_optional_contact(cls, value: Optional[str]) -> Optional[str]:
        """Chuẩn hóa SĐT/email tùy chọn."""
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None


class CustomerResponse(BaseModel):
    """Thông tin hồ sơ khách hàng kèm danh sách địa chỉ giao hàng."""

    id: UUID
    user_id: Optional[UUID] = None
    full_name: str
    phone: Optional[str] = None
    email: Optional[str] = None
    is_loyalty_member: bool = False
    loyalty_enrolled_at: Optional[datetime] = None
    tier: str = "STANDARD"
    total_spent_12m: Decimal = Field(
        default=Decimal("0.00"), max_digits=14, decimal_places=2
    )
    date_of_birth: Optional[date] = None
    tier_updated_at: Optional[datetime] = None
    tier_expires_at: Optional[datetime] = None
    loyalty_points: int
    addresses: List[CustomerAddressResponse] = Field(default_factory=list)
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class CustomerListResponse(BaseModel):
    """Danh sách khách hàng có phân trang."""

    items: List[CustomerResponse]
    total: int
    page: int
    limit: int
    pages: int


# =============================================================================
# 2. SCHEMAS ĐƠN HÀNG, CHI TIẾT & LỊCH SỬ TRẠNG THÁI (FR-D01..D09, D11)
# =============================================================================
class OrderItemCreate(BaseModel):
    """Một dòng sản phẩm trong yêu cầu tạo đơn hàng POS hoặc ONLINE."""

    product_id: UUID = Field(
        ...,
        description="UUID sản phẩm bên Catalog Service.",
    )
    quantity: Decimal = Field(
        ...,
        gt=Decimal("0"),
        max_digits=10,
        decimal_places=3,
        description="Khối lượng/số lượng mua (NUMERIC(10,3), hỗ trợ cân lẻ như 2.500 kg).",
    )


class OrderCreateRequest(BaseModel):
    """Dữ liệu đầu vào khi tạo mới đơn hàng tại quầy POS hoặc đặt ONLINE."""

    channel: OrderChannelLiteral = Field(
        default="POS",
        description="Kênh bán hàng: POS (tại quầy) hoặc ONLINE (đặt web).",
    )
    customer_id: Optional[UUID] = Field(
        default=None,
        description="UUID khách hàng (có thể null khi khách lẻ mua nhanh tại quầy POS).",
    )
    discount_amount: Decimal = Field(
        default=Decimal("0.00"),
        ge=Decimal("0"),
        max_digits=14,
        decimal_places=2,
        description="Số tiền giảm giá thủ công VNĐ (chỉ cho phép tại kênh POS; kênh ONLINE phải dùng coupon_code).",
    )
    coupon_code: Optional[str] = Field(
        default=None,
        max_length=50,
        description="Mã khuyến mãi / voucher áp dụng cho đơn hàng (backend tự xác thực & tính giảm giá).",
    )
    points_to_redeem: int = Field(
        default=0,
        ge=0,
        description="Số điểm tích lũy khách hàng muốn quy đổi giảm giá trên đơn hàng.",
    )
    enroll_loyalty: bool = Field(
        default=False,
        description="Nếu true, đăng ký khách hàng tham gia thành viên tích điểm ngay khi đặt đơn.",
    )
    shipping_fee: Decimal = Field(
        default=Decimal("0.00"),
        ge=Decimal("0"),
        max_digits=14,
        decimal_places=2,
        description="Phí giao hàng VNĐ (NUMERIC(14,2)).",
    )
    shipping_address_snapshot: Optional[str] = Field(
        default=None,
        description="Địa chỉ nhận hàng chụp lại tại thời điểm đặt đơn.",
    )
    note: Optional[str] = Field(
        default=None,
        description="Ghi chú đơn hàng của thu ngân hoặc khách hàng.",
    )
    idempotency_key: Optional[str] = Field(
        default=None,
        max_length=100,
        description="Khóa chống trùng lặp đơn hàng (ưu tiên lấy từ header Idempotency-Key).",
    )
    items: List[OrderItemCreate] = Field(
        ...,
        min_length=1,
        max_length=200,
        description="Danh sách sản phẩm trong đơn (ít nhất 1 dòng, tối đa 200 dòng cứng).",
    )

    @field_validator("shipping_address_snapshot", "note", "idempotency_key")
    @classmethod
    def normalize_optional_text(cls, value: Optional[str]) -> Optional[str]:
        """Chuẩn hóa chuỗi tùy chọn."""
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None

    @field_validator("coupon_code")
    @classmethod
    def normalize_coupon_code(cls, value: Optional[str]) -> Optional[str]:
        """Chuẩn hóa mã khuyến mãi về chữ in hoa và bỏ khoảng trắng thừa."""
        if value is None:
            return None
        cleaned = value.strip().upper()
        return cleaned or None


class OrderItemResponse(BaseModel):
    """Thông tin chi tiết một dòng hàng đã lưu snapshot tại thời điểm mua."""

    id: UUID
    order_id: UUID
    product_id: UUID
    product_sku_snapshot: str
    product_name_snapshot: str
    unit_snapshot: str
    quantity: Decimal = Field(..., max_digits=10, decimal_places=3)
    unit_price_snapshot: Decimal = Field(..., max_digits=14, decimal_places=2)
    line_total: Decimal = Field(..., max_digits=14, decimal_places=2)

    model_config = ConfigDict(from_attributes=True)


class OrderStatusHistoryResponse(BaseModel):
    """Một bản ghi trong nhật ký chuyển trạng thái đơn hàng."""

    id: UUID
    order_id: UUID
    old_status: Optional[str] = None
    new_status: str
    note: Optional[str] = None
    changed_by_user_id: Optional[UUID] = None
    changed_at: datetime

    model_config = ConfigDict(from_attributes=True)


class OrderSummaryResponse(BaseModel):
    """Thông tin tóm tắt đơn hàng dùng cho danh sách phân trang và Payment lookup."""

    id: UUID
    order_code: str
    customer_id: Optional[UUID] = None
    customer_user_id: Optional[UUID] = None
    customer_name: Optional[str] = None
    customer_phone: Optional[str] = None
    channel: str
    status: str
    payment_status: str
    subtotal: Decimal = Field(..., max_digits=14, decimal_places=2)
    discount_amount: Decimal = Field(..., max_digits=14, decimal_places=2)
    coupon_id: Optional[UUID] = None
    coupon_code_snapshot: Optional[str] = None
    coupon_discount_amount: Decimal = Field(
        default=Decimal("0.00"), max_digits=14, decimal_places=2
    )
    tier_discount_amount: Decimal = Field(
        default=Decimal("0.00"), max_digits=14, decimal_places=2
    )
    points_redeemed: int = 0
    points_discount_amount: Decimal = Field(
        default=Decimal("0.00"), max_digits=14, decimal_places=2
    )
    points_earned: int = 0
    shipping_fee: Decimal = Field(..., max_digits=14, decimal_places=2)
    total_amount: Decimal = Field(..., max_digits=14, decimal_places=2)
    shipping_address_snapshot: Optional[str] = None
    note: Optional[str] = None
    idempotency_key: str
    reservation_id: Optional[UUID] = None
    created_by_staff_id: Optional[UUID] = None
    created_at: datetime
    updated_at: datetime
    late_payment: Optional["LatePaymentInfo"] = None

    model_config = ConfigDict(from_attributes=True)


class LatePaymentInfo(BaseModel):
    """Thông tin xử lý đối soát thanh toán đến muộn đính kèm trên đơn."""

    case_id: UUID
    resolution: str
    status: str
    details: Optional[dict] = None


class OrderDetailResponse(OrderSummaryResponse):
    """Thông tin chi tiết đầy đủ một đơn hàng kèm dòng hàng snapshot và lịch sử trạng thái."""

    payment_deadline_at: Optional[datetime] = None
    payment_grace_until: Optional[datetime] = None
    items: List[OrderItemResponse] = Field(default_factory=list)
    status_history: List[OrderStatusHistoryResponse] = Field(default_factory=list)


class OrderListResponse(BaseModel):
    """Danh sách đơn hàng có phân trang."""

    items: List[OrderSummaryResponse]
    total: int
    page: int
    limit: int
    pages: int


class OrderStatusUpdateRequest(BaseModel):
    """Dữ liệu đầu vào khi chuyển trạng thái đơn hàng theo đồ thị hợp lệ (FR-D07)."""

    status: OrderStatusLiteral
    note: Optional[str] = Field(
        default=None,
        description="Ghi chú lý do chuyển trạng thái đơn hàng.",
    )

    @field_validator("note")
    @classmethod
    def normalize_note(cls, value: Optional[str]) -> Optional[str]:
        """Chuẩn hóa ghi chú tùy chọn."""
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None


class OrderCancelRequest(BaseModel):
    """Dữ liệu đầu vào khi hủy đơn hàng (bắt buộc nhập lý do)."""

    reason: str = Field(
        ...,
        min_length=1,
        description="Lý do hủy đơn hàng (bắt buộc).",
    )

    @field_validator("reason")
    @classmethod
    def validate_reason(cls, value: str) -> str:
        """Chặn lý do hủy đơn rỗng hoặc chỉ có khoảng trắng."""
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Lý do hủy đơn hàng không được để trống.")
        return cleaned


class ExpireOverdueOrdersResponse(BaseModel):
    """Kết quả xử lý các đơn hàng PENDING_PAYMENT quá hạn TTL 15 phút."""

    expired_count: int
    expired_order_ids: List[UUID]


# =============================================================================
# 3. SCHEMAS ĐỒNG BỘ NỘI BỘ ORDER <-> PAYMENT (INTERNAL SYNC)
# =============================================================================
class InternalMarkPaidRequest(BaseModel):
    """Payload nội bộ từ Payment Service báo đơn đã thanh toán thành công."""

    payment_id: UUID
    amount: Decimal = Field(..., ge=Decimal("0"), max_digits=14, decimal_places=2)
    method: str = Field(..., min_length=1, max_length=30)
    provider_transaction_id: Optional[str] = Field(default=None, max_length=120)
    paid_at: Optional[datetime] = None
    performed_by_user_id: Optional[UUID] = None


class InternalMarkFailedRequest(BaseModel):
    """Payload nội bộ từ Payment Service báo giao dịch thanh toán thất bại."""

    payment_id: UUID
    reason: str = Field(
        default="Giao dịch thanh toán thất bại",
        min_length=1,
    )
    performed_by_user_id: Optional[UUID] = None

    @field_validator("reason")
    @classmethod
    def validate_reason(cls, value: str) -> str:
        """Đảm bảo lý do thanh toán thất bại không rỗng."""
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Lý do thất bại không được để trống.")
        return cleaned


class InternalMarkRefundedRequest(BaseModel):
    """Payload nội bộ từ Payment Service báo đơn đã được hoàn tiền toàn phần."""

    payment_id: UUID
    refund_id: UUID
    amount: Decimal = Field(..., gt=Decimal("0"), max_digits=14, decimal_places=2)
    reason: str = Field(..., min_length=1)
    performed_by_user_id: Optional[UUID] = None

    @field_validator("reason")
    @classmethod
    def validate_reason(cls, value: str) -> str:
        """Đảm bảo lý do hoàn tiền không rỗng."""
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Lý do hoàn tiền không được để trống.")
        return cleaned


# =============================================================================
# 4. SCHEMAS CẤU HÌNH GIỚI HẠN ĐƠN HÀNG (ORDER LIMIT SETTINGS)
# =============================================================================
class OrderLimitSettingsResponse(BaseModel):
    """Cấu hình trần giá trị, số SKU, khối lượng và số đơn chờ thanh toán."""

    online_max_amount: Decimal = Field(..., max_digits=14, decimal_places=2)
    online_vip_max_amount: Decimal = Field(..., max_digits=14, decimal_places=2)
    vip_tiers: List[str] = Field(default_factory=lambda: ["GOLD", "VIP"])
    pos_max_amount: Decimal = Field(..., max_digits=14, decimal_places=2)
    max_line_items: int
    online_max_weight_kg: Decimal = Field(..., max_digits=10, decimal_places=3)
    max_pending_orders_per_customer: int
    updated_by_user_id: Optional[UUID] = None
    updated_at: datetime


class OrderLimitSettingsUpdate(BaseModel):
    """Payload cập nhật cấu hình giới hạn đơn hàng (chỉ MANAGER/ADMIN)."""

    online_max_amount: Decimal = Field(
        ..., gt=Decimal("0"), max_digits=14, decimal_places=2
    )
    online_vip_max_amount: Decimal = Field(
        ..., gt=Decimal("0"), max_digits=14, decimal_places=2
    )
    vip_tiers: List[CustomerTierLiteral] = Field(
        default_factory=lambda: ["GOLD", "VIP"]
    )
    pos_max_amount: Decimal = Field(
        ..., gt=Decimal("0"), max_digits=14, decimal_places=2
    )
    max_line_items: int = Field(..., ge=1, le=200)
    online_max_weight_kg: Decimal = Field(
        ..., gt=Decimal("0"), max_digits=10, decimal_places=3
    )
    max_pending_orders_per_customer: int = Field(..., ge=1, le=20)

    @field_validator("vip_tiers")
    @classmethod
    def dedupe_vip_tiers(cls, value: List[str]) -> List[str]:
        seen: set[str] = set()
        result: List[str] = []
        for item in value:
            tier = str(item).upper()
            if tier not in seen:
                seen.add(tier)
                result.append(tier)
        return result

    @model_validator(mode="after")
    def validate_vip_cap_gte_standard(self) -> "OrderLimitSettingsUpdate":
        if self.online_vip_max_amount < self.online_max_amount:
            raise ValueError(
                "Trần đơn hàng online cho khách VIP/GOLD phải lớn hơn hoặc bằng trần khách thường."
            )
        return self


# =============================================================================
# 5. SCHEMAS ĐỐI SOÁT THANH TOÁN ĐẾN MUỘN & ĐẶT LẠI ĐƠN (RECONCILIATION & REORDER)
# =============================================================================
class ReconciliationCaseResponse(BaseModel):
    """Hồ sơ đối soát thanh toán đến muộn."""

    id: UUID
    order_id: UUID
    order_code: Optional[str] = None
    payment_id: UUID
    amount: Decimal = Field(..., max_digits=14, decimal_places=2)
    method: str
    provider_transaction_id: Optional[str] = None
    case_type: str
    order_status_at_receipt: str
    resolution: str
    status: str
    details: Optional[dict] = None
    created_at: datetime
    resolved_at: Optional[datetime] = None
    resolved_by_user_id: Optional[UUID] = None
    resolution_note: Optional[str] = None

    model_config = ConfigDict(from_attributes=True)


class ReconciliationCaseListResponse(BaseModel):
    """Danh sách hồ sơ đối soát có phân trang."""

    items: List[ReconciliationCaseResponse]
    total: int
    page: int
    limit: int
    pages: int


class ReconciliationResolveRequest(BaseModel):
    """Yêu cầu đánh dấu đã xử lý thủ công hồ sơ đối soát."""

    note: str = Field(..., min_length=1, max_length=1000)

    @field_validator("note")
    @classmethod
    def validate_note(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Ghi chú xử lý không được để trống.")
        return cleaned


class ReorderPreviewItemResponse(BaseModel):
    """Thông tin từng sản phẩm khi xem trước đặt lại đơn hàng hết hạn/hủy."""

    product_id: UUID
    product_sku: str
    product_name: str
    unit: str
    quantity: Decimal = Field(..., max_digits=10, decimal_places=3)
    old_price: Decimal = Field(..., max_digits=14, decimal_places=2)
    current_price: Optional[Decimal] = Field(
        default=None, max_digits=14, decimal_places=2
    )
    price_changed: bool = False
    available_qty: Decimal = Field(
        default=Decimal("0.000"), max_digits=10, decimal_places=3
    )
    can_add: bool = False
    reason: Optional[str] = None


class ReorderPreviewResponse(BaseModel):
    """Kết quả kiểm tra tồn kho và giá hiện tại khi đặt lại một đơn cũ."""

    order_id: UUID
    order_code: str
    items: List[ReorderPreviewItemResponse]
    addable_count: int
    unavailable_count: int
