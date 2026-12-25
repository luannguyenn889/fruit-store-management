"""
Module: app.api.v1.payments (Payment Service)
Nhiệm vụ: Định nghĩa các REST API endpoints cho Payment Service (`/api/v1/payments*`):
          - `POST /payments`: Tạo giao dịch thanh toán (`CASH`, `BANK_QR`, `VNPAY_MOCK`, `MOMO_MOCK`).
          - `POST /payments/{id}/confirm`: Xác nhận thu tiền idempotent.
          - `POST /payments/callback`: Webhook mô phỏng idempotent từ cổng thanh toán.
          - `POST /payments/{id}/refund`: Hoàn tiền (chỉ `MANAGER`, `ADMIN`).
          - `GET /payments`, `GET /payments/{id}`, `GET /payments/{id}/events`: Tra cứu & sự kiện.
"""

from datetime import datetime
from typing import Any, Dict, List, Optional
from uuid import UUID

from fastapi import APIRouter, Body, Depends, Header, Query, Request, status
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import Actor, require_roles, verify_internal_key
from app.core.exceptions import AppError
from app.db.session import get_db
from app.schemas.payment import (
    PaymentCallbackRequest,
    PaymentConfirmRequest,
    PaymentCreateRequest,
    PaymentEventResponse,
    PaymentListResponse,
    PaymentResponse,
    RefundCompleteRequest,
    RefundCreateRequest,
    RefundListResponse,
    RefundResponse,
    SePayWebhookPayload,
)
from app.services.payment_service import OrderServiceClient, PaymentService

router = APIRouter(
    prefix="/payments",
    tags=["Payments"],
    dependencies=[Depends(verify_internal_key)],
)


def get_order_client() -> OrderServiceClient:
    """Dependency cung cấp `OrderServiceClient` (dễ dàng override khi kiểm thử)."""
    return OrderServiceClient()


def _get_request_id(request: Request) -> Optional[str]:
    return getattr(request.state, "request_id", None) or request.headers.get(
        "x-request-id"
    )


@router.post(
    "",
    response_model=PaymentResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Tạo giao dịch thanh toán (FR-E01, NFR-R02)",
)
async def create_payment(
    request: Request,
    payload: PaymentCreateRequest,
    idempotency_key: Optional[str] = Header(default=None, alias="Idempotency-Key"),
    actor: Actor = Depends(require_roles("STAFF", "MANAGER", "ADMIN", "CUSTOMER")),
    session: AsyncSession = Depends(get_db),
    order_client: OrderServiceClient = Depends(get_order_client),
) -> PaymentResponse:
    """Khởi tạo giao dịch thanh toán cho đơn hàng, đảm bảo idempotent theo `Idempotency-Key`."""
    service = PaymentService(session, order_client=order_client)
    return await service.create_payment(
        payload,
        actor=actor,
        header_idempotency_key=idempotency_key,
        request_id=_get_request_id(request),
    )


@router.post(
    "/callback",
    response_model=PaymentResponse,
    summary="Webhook callback mô phỏng từ cổng thanh toán (FR-E03, AC-06, AC-15)",
)
async def payment_callback(
    request: Request,
    payload: PaymentCallbackRequest,
    session: AsyncSession = Depends(get_db),
    order_client: OrderServiceClient = Depends(get_order_client),
) -> PaymentResponse:
    """Nhận callback từ cổng thanh toán (công khai qua Gateway), xử lý idempotent và đồng bộ Order."""
    service = PaymentService(session, order_client=order_client)
    return await service.process_callback(
        payload,
        request_id=_get_request_id(request),
    )


@router.post(
    "/callback/sepay",
    summary="Webhook nhận thông báo giao dịch từ SePay (HMAC-SHA256)",
)
async def sepay_webhook_callback(
    request: Request,
    x_sepay_signature: Optional[str] = Header(default=None, alias="X-SePay-Signature"),
    x_sepay_timestamp: Optional[str] = Header(default=None, alias="X-SePay-Timestamp"),
    session: AsyncSession = Depends(get_db),
    order_client: OrderServiceClient = Depends(get_order_client),
) -> Dict[str, Any]:
    """Xác thực chữ ký HMAC-SHA256 từ SePay và tự động xác nhận thanh toán đơn hàng."""
    raw_body = await request.body()
    PaymentService.verify_sepay_signature(
        raw_body=raw_body,
        signature_header=x_sepay_signature,
        timestamp_header=x_sepay_timestamp,
    )
    try:
        payload = SePayWebhookPayload.model_validate_json(raw_body)
    except ValidationError as exc:
        raise AppError(
            status_code=422,
            code="VALIDATION_ERROR",
            message="Payload webhook SePay không đúng định dạng.",
            details=exc.errors(),
        ) from exc

    service = PaymentService(session, order_client=order_client)
    return await service.process_sepay_webhook(
        payload,
        request_id=_get_request_id(request),
    )


@router.post(
    "/{payment_id}/confirm",
    response_model=PaymentResponse,
    summary="Xác nhận đã thu tiền giao dịch (FR-E02)",
)
async def confirm_payment(
    request: Request,
    payment_id: UUID,
    payload: Optional[PaymentConfirmRequest] = Body(default=None),
    actor: Actor = Depends(require_roles("STAFF", "MANAGER", "ADMIN")),
    session: AsyncSession = Depends(get_db),
    order_client: OrderServiceClient = Depends(get_order_client),
) -> PaymentResponse:
    """Nhân viên xác nhận đã nhận tiền mặt hoặc chuyển khoản QR, gọi Order mark-paid."""
    service = PaymentService(session, order_client=order_client)
    return await service.confirm_payment(
        payment_id,
        payload,
        actor=actor,
        request_id=_get_request_id(request),
    )


@router.post(
    "/{payment_id}/refund",
    response_model=RefundResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Hoàn tiền giao dịch (FR-E04, chỉ MANAGER/ADMIN)",
)
async def refund_payment(
    request: Request,
    payment_id: UUID,
    payload: RefundCreateRequest,
    idempotency_key: Optional[str] = Header(default=None, alias="Idempotency-Key"),
    actor: Actor = Depends(require_roles("MANAGER", "ADMIN")),
    session: AsyncSession = Depends(get_db),
    order_client: OrderServiceClient = Depends(get_order_client),
) -> RefundResponse:
    """Thực hiện hoàn tiền toàn phần hoặc một phần, bắt buộc có lý do và không vượt số tiền đã thu."""
    service = PaymentService(session, order_client=order_client)
    return await service.refund_payment(
        payment_id,
        payload,
        actor=actor,
        header_idempotency_key=idempotency_key,
        request_id=_get_request_id(request),
    )


@router.get(
    "",
    response_model=PaymentListResponse,
    summary="Tra cứu danh sách giao dịch thanh toán (FR-E05)",
)
async def list_payments(
    order_id: Optional[UUID] = Query(default=None),
    status_filter: Optional[str] = Query(default=None, alias="status"),
    method: Optional[str] = Query(default=None),
    q: Optional[str] = Query(default=None),
    from_date: Optional[datetime] = Query(default=None),
    to_date: Optional[datetime] = Query(default=None),
    page: int = Query(default=1, ge=1),
    limit: int = Query(default=20, ge=1, le=100),
    _actor: Actor = Depends(require_roles("STAFF", "MANAGER", "ADMIN")),
    session: AsyncSession = Depends(get_db),
) -> PaymentListResponse:
    """Danh sách giao dịch thanh toán có lọc theo đơn hàng, trạng thái, phương thức, từ khóa, ngày."""
    service = PaymentService(session)
    return await service.list_payments(
        order_id=order_id,
        status=status_filter,
        method=method,
        q=q,
        from_date=from_date,
        to_date=to_date,
        page=page,
        limit=limit,
    )


@router.get(
    "/refunds",
    response_model=RefundListResponse,
    summary="Danh sách yêu cầu hoàn tiền (mặc định phục vụ đối soát, MANAGER/ADMIN)",
)
async def list_refunds(
    status_filter: Optional[str] = Query(default=None, alias="status"),
    page: int = Query(default=1, ge=1),
    limit: int = Query(default=20, ge=1, le=100),
    _actor: Actor = Depends(require_roles("MANAGER", "ADMIN")),
    session: AsyncSession = Depends(get_db),
) -> RefundListResponse:
    service = PaymentService(session)
    return await service.list_refunds(status=status_filter, page=page, limit=limit)


@router.post(
    "/refunds/{refund_id}/complete",
    response_model=RefundResponse,
    summary="Xác nhận đã hoàn tiền chuyển khoản cho yêu cầu PENDING (MANAGER/ADMIN)",
)
async def complete_pending_refund(
    request: Request,
    refund_id: UUID,
    payload: Optional[RefundCompleteRequest] = Body(default=None),
    actor: Actor = Depends(require_roles("MANAGER", "ADMIN")),
    session: AsyncSession = Depends(get_db),
    order_client: OrderServiceClient = Depends(get_order_client),
) -> RefundResponse:
    service = PaymentService(session, order_client=order_client)
    return await service.complete_pending_refund(
        refund_id,
        payload,
        actor=actor,
        request_id=_get_request_id(request),
    )


@router.get(
    "/{payment_id}",
    response_model=PaymentResponse,
    summary="Xem chi tiết giao dịch thanh toán kèm lịch sử sự kiện và hoàn tiền",
)
async def get_payment_detail(
    payment_id: UUID,
    _actor: Actor = Depends(require_roles("STAFF", "MANAGER", "ADMIN")),
    session: AsyncSession = Depends(get_db),
) -> PaymentResponse:
    """Lấy thông tin chi tiết giao dịch thanh toán theo ID."""
    service = PaymentService(session)
    return await service.get_payment_detail(payment_id)


@router.get(
    "/{payment_id}/events",
    response_model=List[PaymentEventResponse],
    summary="Xem nhật ký sự kiện callback của giao dịch",
)
async def list_payment_events(
    payment_id: UUID,
    _actor: Actor = Depends(require_roles("STAFF", "MANAGER", "ADMIN")),
    session: AsyncSession = Depends(get_db),
) -> List[PaymentEventResponse]:
    """Lấy danh sách nhật ký sự kiện của một giao dịch thanh toán."""
    service = PaymentService(session)
    return await service.list_payment_events(payment_id)
