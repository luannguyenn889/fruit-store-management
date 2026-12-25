"""
Module: app.schemas.payment (Payment Service)
Nhiệm vụ: Định nghĩa Pydantic v2 DTO cho giao dịch thanh toán, xác nhận thu tiền,
          webhook callback, hoàn tiền và nhật ký sự kiện (FR-E01..E06, NFR-K04, NFR-K06).
          - Tiền tệ dùng `Decimal` (2 chữ số thập phân), tuyệt đối không dùng `float`.
          - Chặn các trường không hợp lệ (`extra="forbid"`) để không bao giờ nhận/lưu số thẻ thật.
"""

from datetime import datetime
from decimal import Decimal
from typing import Annotated, Any, Dict, List, Literal, Optional
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, PlainSerializer, field_validator

PaymentMethod = Literal["CASH", "BANK_QR", "VNPAY_MOCK", "MOMO_MOCK"]
PaymentStatus = Literal["PENDING", "SUCCEEDED", "FAILED", "REFUNDED"]
RefundStatus = Literal["PENDING", "SUCCEEDED", "FAILED"]
PaymentEventType = Literal[
    "CREATED", "CALLBACK_RECEIVED", "SUCCEEDED", "FAILED", "REFUNDED"
]

DecimalMoney = Annotated[
    Decimal,
    PlainSerializer(lambda v: f"{v:.2f}", return_type=str, when_used="json"),
]


class PaymentCreateRequest(BaseModel):
    """Payload tạo mới giao dịch thanh toán (`POST /api/v1/payments`)."""

    model_config = ConfigDict(extra="forbid")

    order_id: UUID
    order_code: Optional[str] = Field(default=None, min_length=1, max_length=40)
    amount: Optional[Decimal] = Field(default=None, gt=Decimal("0"))
    method: PaymentMethod
    idempotency_key: Optional[str] = Field(default=None, min_length=1, max_length=100)

    @field_validator("order_code")
    @classmethod
    def strip_order_code(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("Mã đơn hàng không được để trống.")
        return cleaned


class PaymentConfirmRequest(BaseModel):
    """Payload tùy chọn khi nhân viên xác nhận thu tiền (`POST /api/v1/payments/{id}/confirm`)."""

    model_config = ConfigDict(extra="forbid")

    provider_transaction_id: Optional[str] = Field(default=None, max_length=150)

    @field_validator("provider_transaction_id")
    @classmethod
    def strip_txn_id(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        cleaned = v.strip()
        return cleaned or None


class PaymentCallbackRequest(BaseModel):
    """Payload webhook mô phỏng từ cổng thanh toán (`POST /api/v1/payments/callback`)."""

    model_config = ConfigDict(extra="forbid")

    payment_id: Optional[UUID] = None
    order_id: Optional[UUID] = None
    provider_event_id: Optional[str] = Field(default=None, max_length=150)
    provider_transaction_id: Optional[str] = Field(default=None, max_length=150)
    status: Literal["SUCCEEDED", "FAILED"]
    reason: Optional[str] = Field(default=None, max_length=500)
    raw_payload: Optional[Dict[str, Any]] = None


class SePayWebhookPayload(BaseModel):
    """Payload webhook từ SePay khi có biến động số dư ngân hàng."""

    model_config = ConfigDict(extra="allow")

    id: int
    gateway: Optional[str] = None
    transactionDate: Optional[str] = None
    accountNumber: Optional[str] = None
    code: Optional[str] = None
    content: Optional[str] = None
    transferType: Literal["in", "out"]
    transferAmount: Decimal = Field(gt=Decimal("0"))
    referenceCode: Optional[str] = None
    description: Optional[str] = None


class RefundCreateRequest(BaseModel):
    """Payload yêu cầu hoàn tiền (`POST /api/v1/payments/{id}/refund`)."""

    model_config = ConfigDict(extra="forbid")

    amount: Decimal = Field(gt=Decimal("0"))
    reason: str = Field(min_length=1, max_length=1000)
    idempotency_key: Optional[str] = Field(default=None, min_length=1, max_length=100)

    @field_validator("reason")
    @classmethod
    def validate_reason_not_blank(cls, v: str) -> str:
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("Lý do hoàn tiền không được để trống.")
        return cleaned


class PaymentEventResponse(BaseModel):
    """DTO nhật ký sự kiện giao dịch."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    payment_id: UUID
    event_type: str
    provider_event_id: Optional[str] = None
    raw_payload: Optional[Dict[str, Any]] = None
    created_at: datetime


class RefundCompleteRequest(BaseModel):
    """Payload xác nhận đã hoàn tiền chuyển khoản cho giao dịch PENDING."""

    model_config = ConfigDict(extra="forbid")

    bank_reference: Optional[str] = Field(default=None, max_length=150)
    note: Optional[str] = Field(default=None, max_length=500)


class RefundResponse(BaseModel):
    """DTO bản ghi hoàn tiền."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    payment_id: UUID
    amount: DecimalMoney
    status: str
    idempotency_key: str
    reason: str
    requested_by_user_id: Optional[UUID] = None
    refunded_at: Optional[datetime] = None
    created_at: datetime


class RefundAdminItemResponse(RefundResponse):
    """DTO hoàn tiền mở rộng kèm thông tin đơn hàng phục vụ màn quản trị."""

    order_id: UUID
    order_code: str
    payment_method: str
    payment_status: str


class RefundListResponse(BaseModel):
    """DTO phân trang danh sách yêu cầu hoàn tiền."""

    items: List[RefundAdminItemResponse]
    total: int
    page: int
    limit: int
    pages: int


class PaymentSummaryResponse(BaseModel):
    """DTO tóm tắt giao dịch cho màn danh sách `GET /api/v1/payments`."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    order_id: UUID
    order_code: str
    amount: DecimalMoney
    method: str
    status: str
    idempotency_key: str
    provider_transaction_id: Optional[str] = None
    qr_url: Optional[str] = None
    qr_content: Optional[str] = None
    paid_at: Optional[datetime] = None
    created_at: datetime
    updated_at: datetime


class PaymentResponse(PaymentSummaryResponse):
    """DTO chi tiết giao dịch kèm danh sách hoàn tiền và sự kiện."""

    refunds: List[RefundResponse] = Field(default_factory=list)
    events: List[PaymentEventResponse] = Field(default_factory=list)


class PaymentListResponse(BaseModel):
    """DTO phân trang danh sách giao dịch thanh toán."""

    items: List[PaymentSummaryResponse]
    total: int
    page: int
    limit: int
    pages: int
