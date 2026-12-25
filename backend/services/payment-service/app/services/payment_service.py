"""
Module: app.services.payment_service (Payment Service)
Nhiệm vụ: Xử lý nghiệp vụ thanh toán, xác nhận thu tiền, webhook callback idempotent,
          hoàn tiền (Refund) và đồng bộ trạng thái sang Order Service (:8004) qua HTTP REST.
          Tuân thủ FR-E01..E06, NFR-K04, NFR-K06, NFR-R02, AC-06, AC-15.
"""

from datetime import datetime, timezone
from decimal import Decimal
import hashlib
import hmac
import logging
from math import ceil
import time
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote_plus
from uuid import UUID, uuid4

import httpx
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.deps import Actor
from app.core.exceptions import AppError
from app.models.payment import Payment, PaymentEvent, Refund
from app.repositories.payment_repository import PaymentRepository
from app.schemas.payment import (
    PaymentCallbackRequest,
    PaymentConfirmRequest,
    PaymentCreateRequest,
    PaymentEventResponse,
    PaymentListResponse,
    PaymentResponse,
    PaymentSummaryResponse,
    RefundAdminItemResponse,
    RefundCompleteRequest,
    RefundCreateRequest,
    RefundListResponse,
    RefundResponse,
    SePayWebhookPayload,
)

logger = logging.getLogger("payment-service")


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _quantize_money(value: Decimal) -> Decimal:
    return Decimal(value).quantize(Decimal("0.01"))


def build_qr_metadata(
    method: str, order_code: str, amount: Decimal
) -> Tuple[Optional[str], Optional[str]]:
    """Sinh `qr_url` (VietQR động) và `qr_content` cho phương thức thanh toán."""
    normalized_amount = _quantize_money(amount)
    if method == "BANK_QR":
        qr_url = (
            f"https://img.vietqr.io/image/"
            f"{settings.VIETQR_BANK_ID}-{settings.VIETQR_ACCOUNT_NO}-compact2.png"
            f"?amount={int(normalized_amount)}&addInfo={quote_plus(order_code)}"
        )
        qr_content = f"FRUITSTORE|{order_code}|{normalized_amount:.2f}"
        return qr_url, qr_content
    if method in ("VNPAY_MOCK", "MOMO_MOCK"):
        return None, f"FRUITSTORE|{method}|{order_code}|{normalized_amount:.2f}"
    return None, None


def to_payment_summary(payment: Payment) -> PaymentSummaryResponse:
    """Chuyển ORM `Payment` sang `PaymentSummaryResponse` kèm `qr_url` và `qr_content`."""
    qr_url, qr_content = build_qr_metadata(
        payment.method, payment.order_code, payment.amount
    )
    return PaymentSummaryResponse(
        id=payment.id,
        order_id=payment.order_id,
        order_code=payment.order_code,
        amount=payment.amount,
        method=payment.method,
        status=payment.status,
        idempotency_key=payment.idempotency_key,
        provider_transaction_id=payment.provider_transaction_id,
        qr_url=qr_url,
        qr_content=qr_content,
        paid_at=payment.paid_at,
        created_at=payment.created_at,
        updated_at=payment.updated_at,
    )


def to_payment_response(payment: Payment) -> PaymentResponse:
    """Chuyển ORM `Payment` sang `PaymentResponse` đầy đủ kèm `refunds` và `events`."""
    summary = to_payment_summary(payment)
    return PaymentResponse(
        **summary.model_dump(),
        refunds=[RefundResponse.model_validate(r) for r in (payment.refunds or [])],
        events=[PaymentEventResponse.model_validate(e) for e in (payment.events or [])],
    )


class OrderServiceClient:
    """Client HTTP REST nội bộ giao tiếp với Order Service (:8004)."""

    def __init__(self, base_url: Optional[str] = None) -> None:
        self.base_url = (base_url or settings.ORDER_SERVICE_URL).rstrip("/")

    def _headers(self, request_id: Optional[str] = None) -> Dict[str, str]:
        headers = {"X-Internal-Key": settings.INTERNAL_API_KEY}
        if request_id:
            headers["X-Request-ID"] = request_id
        return headers

    async def get_order(
        self, order_id: UUID, request_id: Optional[str] = None
    ) -> Dict[str, Any]:
        url = f"{self.base_url}/api/v1/orders/internal/{order_id}"
        try:
            async with httpx.AsyncClient(timeout=8.0) as client:
                resp = await client.get(url, headers=self._headers(request_id))
        except httpx.RequestError as exc:
            logger.error("Không thể kết nối Order Service tại %s: %s", url, exc)
            raise AppError(
                status_code=503,
                code="ORDER_SERVICE_UNAVAILABLE",
                message="Order Service tạm thời không phản hồi. Vui lòng thử lại sau.",
            ) from exc

        if resp.status_code == 404:
            raise AppError(
                status_code=404,
                code="ORDER_NOT_FOUND",
                message="Không tìm thấy đơn hàng cần thanh toán.",
                details={"order_id": str(order_id)},
            )
        if resp.status_code >= 400:
            raise AppError(
                status_code=502,
                code="ORDER_SERVICE_ERROR",
                message="Không thể xác thực thông tin đơn hàng từ Order Service.",
                details={"status_code": resp.status_code},
            )
        return resp.json()

    async def mark_paid(
        self,
        *,
        order_id: UUID,
        payment_id: UUID,
        amount: Decimal,
        method: str,
        provider_transaction_id: Optional[str],
        paid_at: datetime,
        performed_by_user_id: Optional[UUID],
        request_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        url = f"{self.base_url}/api/v1/orders/internal/{order_id}/mark-paid"
        payload = {
            "payment_id": str(payment_id),
            "amount": f"{_quantize_money(amount):.2f}",
            "method": method,
            "provider_transaction_id": provider_transaction_id,
            "paid_at": paid_at.isoformat(),
            "performed_by_user_id": (
                str(performed_by_user_id) if performed_by_user_id else None
            ),
        }
        return await self._post_internal(url, payload, request_id=request_id)

    async def mark_failed(
        self,
        *,
        order_id: UUID,
        payment_id: UUID,
        reason: str,
        performed_by_user_id: Optional[UUID],
        request_id: Optional[str] = None,
    ) -> None:
        url = f"{self.base_url}/api/v1/orders/internal/{order_id}/mark-failed"
        payload = {
            "payment_id": str(payment_id),
            "reason": reason,
            "performed_by_user_id": (
                str(performed_by_user_id) if performed_by_user_id else None
            ),
        }
        await self._post_internal(url, payload, request_id=request_id)

    async def mark_refunded(
        self,
        *,
        order_id: UUID,
        payment_id: UUID,
        refund_id: UUID,
        amount: Decimal,
        reason: str,
        request_id: Optional[str] = None,
    ) -> None:
        url = f"{self.base_url}/api/v1/orders/internal/{order_id}/mark-refunded"
        payload = {
            "payment_id": str(payment_id),
            "refund_id": str(refund_id),
            "amount": f"{_quantize_money(amount):.2f}",
            "reason": reason,
        }
        await self._post_internal(url, payload, request_id=request_id)

    async def _post_internal(
        self,
        url: str,
        payload: Dict[str, Any],
        request_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                resp = await client.post(
                    url, json=payload, headers=self._headers(request_id)
                )
        except httpx.RequestError as exc:
            logger.error("Lỗi kết nối khi gọi Order Service %s: %s", url, exc)
            raise AppError(
                status_code=503,
                code="ORDER_SERVICE_UNAVAILABLE",
                message="Không thể đồng bộ trạng thái sang Order Service.",
            ) from exc

        if resp.status_code >= 400:
            detail_body: Any
            try:
                detail_body = resp.json()
            except ValueError:
                detail_body = {"raw": resp.text}
            raise AppError(
                status_code=502 if resp.status_code >= 500 else resp.status_code,
                code=(
                    detail_body.get("code", "ORDER_SYNC_FAILED")
                    if isinstance(detail_body, dict)
                    else "ORDER_SYNC_FAILED"
                ),
                message=(
                    detail_body.get(
                        "message", "Không thể đồng bộ trạng thái đơn hàng."
                    )
                    if isinstance(detail_body, dict)
                    else "Không thể đồng bộ trạng thái đơn hàng."
                ),
                details=detail_body if isinstance(detail_body, dict) else {},
            )
        try:
            body = resp.json()
            return body if isinstance(body, dict) else {}
        except ValueError:
            return {}


class PaymentService:
    """Lớp xử lý nghiệp vụ chính cho Payment Service (:8005)."""

    def __init__(
        self,
        session: AsyncSession,
        order_client: Optional[OrderServiceClient] = None,
    ) -> None:
        self.session = session
        self.repo = PaymentRepository(session)
        self.order_client = order_client or OrderServiceClient()

    @staticmethod
    def resolve_idempotency_key(
        header_key: Optional[str], body_key: Optional[str]
    ) -> str:
        """Ưu tiên header `Idempotency-Key`, fallback sang `body.idempotency_key`."""
        resolved = (header_key or body_key or "").strip()
        if not resolved:
            raise AppError(
                status_code=422,
                code="MISSING_IDEMPOTENCY_KEY",
                message="Thiếu khóa Idempotency-Key bắt buộc.",
            )
        if len(resolved) > 100:
            raise AppError(
                status_code=422,
                code="INVALID_IDEMPOTENCY_KEY",
                message="Idempotency-Key không được vượt quá 100 ký tự.",
            )
        return resolved

    async def create_payment(
        self,
        payload: PaymentCreateRequest,
        *,
        actor: Actor,
        header_idempotency_key: Optional[str] = None,
        request_id: Optional[str] = None,
    ) -> PaymentResponse:
        """
        Tạo giao dịch thanh toán mới (`CASH`, `BANK_QR`, `VNPAY_MOCK`, `MOMO_MOCK`).
        Idempotent theo `Idempotency-Key`.
        """
        idem_key = self.resolve_idempotency_key(
            header_idempotency_key, payload.idempotency_key
        )

        existing = await self.repo.get_by_idempotency_key(idem_key)
        if existing:
            return to_payment_response(existing)

        order_data = await self.order_client.get_order(
            payload.order_id, request_id=request_id
        )

        if actor.role == "CUSTOMER":
            owner_user_id = order_data.get("customer_user_id") or order_data.get(
                "user_id"
            )
            if owner_user_id and str(owner_user_id) != str(actor.id):
                raise AppError(
                    status_code=403,
                    code="FORBIDDEN",
                    message="Bạn không có quyền thanh toán cho đơn hàng của người khác.",
                )

        if order_data.get("payment_status") == "PAID" or order_data.get("status") in (
            "CANCELLED",
            "EXPIRED",
        ):
            raise AppError(
                status_code=409,
                code="ORDER_NOT_PAYABLE",
                message="Đơn hàng đã thanh toán hoặc không còn ở trạng thái cho phép thanh toán.",
                details={
                    "order_status": order_data.get("status"),
                    "payment_status": order_data.get("payment_status"),
                },
            )

        raw_deadline = order_data.get("payment_deadline_at")
        if raw_deadline:
            try:
                deadline = datetime.fromisoformat(str(raw_deadline).replace("Z", "+00:00"))
                if deadline.tzinfo is None:
                    deadline = deadline.replace(tzinfo=timezone.utc)
                if _utc_now() > deadline:
                    raise AppError(
                        status_code=409,
                        code="PAYMENT_WINDOW_CLOSED",
                        message="Đã hết thời gian thanh toán 15 phút cho đơn hàng này.",
                        details={"payment_deadline_at": raw_deadline},
                    )
            except ValueError:
                pass

        already_paid = await self.repo.get_succeeded_by_order_id(payload.order_id)
        if already_paid:
            raise AppError(
                status_code=409,
                code="ORDER_ALREADY_PAID",
                message="Đơn hàng này đã có giao dịch thanh toán thành công.",
            )

        order_code = payload.order_code or str(order_data.get("order_code") or "")
        if not order_code:
            raise AppError(
                status_code=422,
                code="INVALID_ORDER_CODE",
                message="Không xác định được mã đơn hàng để tạo giao dịch.",
            )

        order_total_raw = order_data.get("total_amount")
        if payload.amount is not None:
            amount = _quantize_money(payload.amount)
            if order_total_raw is not None:
                expected_amount = _quantize_money(Decimal(str(order_total_raw)))
                if amount != expected_amount:
                    raise AppError(
                        status_code=400,
                        code="AMOUNT_MISMATCH",
                        message="Số tiền thanh toán không khớp với tổng tiền đơn hàng.",
                        details={
                            "expected": f"{expected_amount:.2f}",
                            "received": f"{amount:.2f}",
                        },
                    )
        elif order_total_raw is not None:
            amount = _quantize_money(Decimal(str(order_total_raw)))
        else:
            raise AppError(
                status_code=422,
                code="INVALID_AMOUNT",
                message="Thiếu số tiền thanh toán hợp lệ.",
            )

        payment = Payment(
            order_id=payload.order_id,
            order_code=order_code,
            amount=amount,
            method=payload.method,
            status="PENDING",
            idempotency_key=idem_key,
        )
        await self.repo.add_payment(payment)
        await self.repo.add_event(
            PaymentEvent(
                payment_id=payment.id,
                event_type="CREATED",
                raw_payload={
                    "order_id": str(payload.order_id),
                    "order_code": order_code,
                    "amount": f"{amount:.2f}",
                    "method": payload.method,
                    "actor_id": str(actor.id),
                },
            )
        )

        try:
            await self.session.commit()
        except IntegrityError:
            await self.session.rollback()
            replayed = await self.repo.get_by_idempotency_key(idem_key)
            if replayed:
                return to_payment_response(replayed)
            raise

        created = await self.repo.get_by_id(payment.id)
        return to_payment_response(created)  # type: ignore[arg-type]

    async def confirm_payment(
        self,
        payment_id: UUID,
        payload: Optional[PaymentConfirmRequest],
        *,
        actor: Actor,
        request_id: Optional[str] = None,
    ) -> PaymentResponse:
        """
        Xác nhận đã thu tiền (CASH hoặc BANK_QR tại quầy).
        Idempotent: gọi lặp trả về giao dịch `SUCCEEDED` cũ và không gọi `mark-paid` lần 2.
        """
        payment = await self.repo.get_by_id(payment_id, for_update=True)
        if not payment:
            raise AppError(
                status_code=404,
                code="PAYMENT_NOT_FOUND",
                message="Không tìm thấy giao dịch thanh toán.",
            )

        if payment.status == "SUCCEEDED" or payment.status == "REFUNDED":
            return to_payment_response(payment)

        if payment.status == "FAILED":
            raise AppError(
                status_code=409,
                code="INVALID_PAYMENT_STATUS",
                message="Giao dịch đã thất bại, không thể xác nhận thu tiền.",
            )

        existing_succeeded = await self.repo.get_succeeded_by_order_id(payment.order_id)
        if existing_succeeded and existing_succeeded.id != payment.id:
            raise AppError(
                status_code=409,
                code="ORDER_ALREADY_PAID",
                message="Đơn hàng này đã có giao dịch thanh toán thành công khác.",
            )

        now = _utc_now()
        txn_id = (
            payload.provider_transaction_id if payload else None
        ) or payment.provider_transaction_id
        if not txn_id:
            txn_id = f"{payment.method}-{uuid4().hex[:10].upper()}"

        payment.status = "SUCCEEDED"
        payment.paid_at = now
        payment.provider_transaction_id = txn_id
        payment.updated_at = now

        await self.repo.add_event(
            PaymentEvent(
                payment_id=payment.id,
                event_type="SUCCEEDED",
                raw_payload={
                    "confirmed_by": str(actor.id),
                    "role": actor.role,
                    "provider_transaction_id": txn_id,
                },
            )
        )

        order_resp = await self.order_client.mark_paid(
            order_id=payment.order_id,
            payment_id=payment.id,
            amount=payment.amount,
            method=payment.method,
            provider_transaction_id=txn_id,
            paid_at=now,
            performed_by_user_id=actor.id,
            request_id=request_id,
        )
        await self._handle_late_payment_refund_if_needed(
            payment=payment,
            order_resp=order_resp,
            now=now,
            actor_id=actor.id,
            request_id=request_id,
        )

        pid = payment.id
        await self.session.commit()
        self.session.expire_all()
        refreshed = await self.repo.get_by_id(pid)
        return to_payment_response(refreshed)  # type: ignore[arg-type]

    async def _handle_late_payment_refund_if_needed(
        self,
        *,
        payment: Payment,
        order_resp: Optional[Dict[str, Any]],
        now: datetime,
        actor_id: Optional[UUID],
        request_id: Optional[str] = None,
    ) -> None:
        """
        Nếu Order Service trả `late_payment.resolution == 'REFUND_REQUIRED'`:
        - Vẫn giữ `payment.status = 'SUCCEEDED'` (tiền thật đã vào).
        - Tạo bản ghi `Refund` idempotent (`late-refund-{payment.id}`):
          + `VNPAY_MOCK`/`MOMO_MOCK`: tự động hoàn (`SUCCEEDED`), đổi `payment.status = 'REFUNDED'`, gọi `mark_refunded`.
          + `BANK_QR`/`CASH`: tạo `Refund(status='PENDING')` để Manager xác nhận sau khi chuyển trả.
        """
        late = (order_resp or {}).get("late_payment") if isinstance(order_resp, dict) else None
        if not isinstance(late, dict) or late.get("resolution") != "REFUND_REQUIRED":
            return

        refund_idem = f"late-refund-{payment.id}"
        existing_refund = await self.repo.get_refund_by_idempotency_key(refund_idem)
        if existing_refund is not None:
            return

        reason = "Thanh toán đến muộn – đơn đã hết hạn/hết hàng."
        is_mock = payment.method in ("VNPAY_MOCK", "MOMO_MOCK")
        refund = Refund(
            payment_id=payment.id,
            amount=payment.amount,
            status="SUCCEEDED" if is_mock else "PENDING",
            idempotency_key=refund_idem,
            reason=reason,
            requested_by_user_id=actor_id,
            refunded_at=now if is_mock else None,
        )
        await self.repo.add_refund(refund)

        if is_mock:
            payment.status = "REFUNDED"
            payment.updated_at = now
            await self.repo.add_event(
                PaymentEvent(
                    payment_id=payment.id,
                    event_type="LATE_PAYMENT_REFUNDED",
                    raw_payload={
                        "case_id": late.get("case_id"),
                        "refund_id": str(refund.id),
                        "reason": reason,
                        "auto_mock": True,
                    },
                )
            )
            await self.order_client.mark_refunded(
                order_id=payment.order_id,
                payment_id=payment.id,
                refund_id=refund.id,
                amount=payment.amount,
                reason=reason,
                request_id=request_id,
            )
        else:
            await self.repo.add_event(
                PaymentEvent(
                    payment_id=payment.id,
                    event_type="LATE_PAYMENT_REFUND_PENDING",
                    raw_payload={
                        "case_id": late.get("case_id"),
                        "refund_id": str(refund.id),
                        "reason": reason,
                    },
                )
            )

    async def process_callback(
        self,
        payload: PaymentCallbackRequest,
        *,
        request_id: Optional[str] = None,
    ) -> PaymentResponse:
        """
        Xử lý webhook callback mô phỏng từ cổng thanh toán.
        Idempotent theo `provider_event_id`, `provider_transaction_id` và trạng thái đơn.
        """
        if payload.provider_event_id:
            existing_event = await self.repo.get_event_by_provider_event_id(
                payload.provider_event_id
            )
            if existing_event:
                replayed = await self.repo.get_by_id(existing_event.payment_id)
                if replayed:
                    return to_payment_response(replayed)

        payment: Optional[Payment] = None
        if payload.payment_id is not None:
            payment = await self.repo.get_by_id(payload.payment_id, for_update=True)
        if payment is None and payload.order_id is not None:
            payment = await self.repo.get_latest_by_order_id(
                payload.order_id, for_update=True
            )
        if payment is None and payload.provider_transaction_id:
            payment = await self.repo.get_by_provider_transaction_id(
                payload.provider_transaction_id, for_update=True
            )
        if (
            payment is None
            and payload.payment_id is None
            and payload.order_id is None
            and not payload.provider_transaction_id
        ):
            raise AppError(
                status_code=422,
                code="VALIDATION_ERROR",
                message="Cần cung cấp payment_id, order_id hoặc provider_transaction_id.",
            )

        if not payment:
            raise AppError(
                status_code=404,
                code="PAYMENT_NOT_FOUND",
                message="Không tìm thấy giao dịch thanh toán tương ứng với callback.",
            )

        await self.repo.add_event(
            PaymentEvent(
                payment_id=payment.id,
                event_type="CALLBACK_RECEIVED",
                provider_event_id=payload.provider_event_id,
                raw_payload=payload.raw_payload
                or {
                    "status": payload.status,
                    "provider_transaction_id": payload.provider_transaction_id,
                    "reason": payload.reason,
                },
            )
        )

        if payload.status == "SUCCEEDED":
            if payment.status in ("SUCCEEDED", "REFUNDED"):
                await self.session.commit()
                refreshed = await self.repo.get_by_id(payment.id)
                return to_payment_response(refreshed)  # type: ignore[arg-type]

            if payment.status == "FAILED":
                await self.session.rollback()
                raise AppError(
                    status_code=409,
                    code="INVALID_PAYMENT_STATUS",
                    message="Giao dịch đã thất bại trước đó, không thể cập nhật thành công.",
                )

            other_succeeded = await self.repo.get_succeeded_by_order_id(
                payment.order_id
            )
            if other_succeeded and other_succeeded.id != payment.id:
                await self.session.rollback()
                raise AppError(
                    status_code=409,
                    code="ORDER_ALREADY_PAID",
                    message="Đơn hàng này đã có một giao dịch thành công khác.",
                )

            now = _utc_now()
            txn_id = (
                payload.provider_transaction_id
                or payment.provider_transaction_id
                or f"{payment.method}-{uuid4().hex[:10].upper()}"
            )
            payment.status = "SUCCEEDED"
            payment.paid_at = now
            payment.provider_transaction_id = txn_id
            payment.updated_at = now

            await self.repo.add_event(
                PaymentEvent(
                    payment_id=payment.id,
                    event_type="SUCCEEDED",
                    raw_payload={"provider_transaction_id": txn_id},
                )
            )

            order_resp = await self.order_client.mark_paid(
                order_id=payment.order_id,
                payment_id=payment.id,
                amount=payment.amount,
                method=payment.method,
                provider_transaction_id=txn_id,
                paid_at=now,
                performed_by_user_id=None,
                request_id=request_id,
            )
            await self._handle_late_payment_refund_if_needed(
                payment=payment,
                order_resp=order_resp,
                now=now,
                actor_id=None,
                request_id=request_id,
            )

        else:  # FAILED
            if payment.status in ("SUCCEEDED", "REFUNDED"):
                await self.session.rollback()
                raise AppError(
                    status_code=409,
                    code="PAYMENT_ALREADY_SUCCEEDED",
                    message="Giao dịch đã thanh toán thành công, không thể chuyển sang thất bại.",
                )

            if payment.status == "FAILED":
                await self.session.commit()
                refreshed = await self.repo.get_by_id(payment.id)
                return to_payment_response(refreshed)  # type: ignore[arg-type]

            reason = payload.reason or "Thanh toán thất bại từ cổng thanh toán."
            payment.status = "FAILED"
            if payload.provider_transaction_id and not payment.provider_transaction_id:
                payment.provider_transaction_id = payload.provider_transaction_id
            payment.updated_at = _utc_now()

            await self.repo.add_event(
                PaymentEvent(
                    payment_id=payment.id,
                    event_type="FAILED",
                    raw_payload={"reason": reason},
                )
            )

            await self.order_client.mark_failed(
                order_id=payment.order_id,
                payment_id=payment.id,
                reason=reason,
                performed_by_user_id=None,
                request_id=request_id,
            )

        pid = payment.id
        await self.session.commit()
        self.session.expire_all()
        refreshed = await self.repo.get_by_id(pid)
        return to_payment_response(refreshed)  # type: ignore[arg-type]

    @staticmethod
    def verify_sepay_signature(
        raw_body: bytes,
        signature_header: Optional[str],
        timestamp_header: Optional[str],
    ) -> None:
        """Xác thực chữ ký `X-SePay-Signature` (HMAC-SHA256) từ SePay webhook."""
        secret = (settings.SEPAY_WEBHOOK_SECRET or "").strip()
        if not secret:
            raise AppError(
                status_code=503,
                code="SEPAY_NOT_CONFIGURED",
                message="Chưa cấu hình SEPAY_WEBHOOK_SECRET trên Payment Service.",
            )
        if not signature_header:
            raise AppError(
                status_code=401,
                code="INVALID_WEBHOOK_SIGNATURE",
                message="Thiếu header X-SePay-Signature.",
            )

        try:
            raw_body_str = raw_body.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise AppError(
                status_code=400,
                code="INVALID_PAYLOAD",
                message="Body webhook không hợp lệ (UTF-8).",
            ) from exc

        if timestamp_header:
            try:
                req_ts = int(timestamp_header)
            except ValueError as exc:
                raise AppError(
                    status_code=400,
                    code="INVALID_WEBHOOK_TIMESTAMP",
                    message="X-SePay-Timestamp không hợp lệ.",
                ) from exc
            if abs(int(time.time()) - req_ts) > 300:
                raise AppError(
                    status_code=401,
                    code="EXPIRED_WEBHOOK_SIGNATURE",
                    message="Chữ ký webhook SePay đã hết hạn.",
                )
            signed_message = f"{timestamp_header}.{raw_body_str}"
        else:
            signed_message = raw_body_str

        computed_hash = hmac.new(
            secret.encode("utf-8"),
            signed_message.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()
        expected_with_prefix = f"sha256={computed_hash}"
        if not (
            hmac.compare_digest(expected_with_prefix, signature_header)
            or hmac.compare_digest(computed_hash, signature_header)
        ):
            raise AppError(
                status_code=401,
                code="INVALID_WEBHOOK_SIGNATURE",
                message="Chữ ký webhook SePay không hợp lệ.",
            )

    async def process_sepay_webhook(
        self,
        payload: SePayWebhookPayload,
        *,
        request_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Xử lý webhook biến động số dư từ SePay và tự động gạch nợ đơn hàng."""
        if payload.transferType != "in":
            return {"success": True, "ignored": True, "reason": "OUTGOING_TRANSFER"}

        provider_event_id = f"sepay:{payload.id}"
        existing_event = await self.repo.get_event_by_provider_event_id(
            provider_event_id
        )
        if existing_event:
            return {
                "success": True,
                "duplicate": True,
                "payment_id": str(existing_event.payment_id),
            }

        search_text = " ".join(
            part for part in (payload.code, payload.content, payload.description) if part
        )
        payment = await self.repo.find_pending_by_transfer_text(
            search_text, for_update=True
        )
        if not payment:
            logger.info(
                "Bỏ qua webhook SePay id=%s: không khớp giao dịch PENDING nào (content=%r)",
                payload.id,
                payload.content,
            )
            return {"success": True, "ignored": True, "reason": "PAYMENT_NOT_FOUND"}

        received_amount = _quantize_money(payload.transferAmount)
        if received_amount < payment.amount:
            await self.repo.add_event(
                PaymentEvent(
                    payment_id=payment.id,
                    event_type="CALLBACK_RECEIVED",
                    provider_event_id=provider_event_id,
                    raw_payload={
                        **payload.model_dump(mode="json"),
                        "ignored_reason": "UNDERPAID",
                        "expected_amount": str(payment.amount),
                        "received_amount": str(received_amount),
                    },
                )
            )
            await self.session.commit()
            return {
                "success": True,
                "ignored": True,
                "reason": "UNDERPAID",
                "payment_id": str(payment.id),
            }

        updated = await self.process_callback(
            PaymentCallbackRequest(
                payment_id=payment.id,
                order_id=payment.order_id,
                provider_event_id=provider_event_id,
                provider_transaction_id=payload.referenceCode or f"SEPAY-{payload.id}",
                status="SUCCEEDED",
                raw_payload=payload.model_dump(mode="json"),
            ),
            request_id=request_id,
        )
        return {
            "success": True,
            "payment_id": str(updated.id),
            "order_id": str(updated.order_id),
            "status": updated.status,
        }

    async def refund_payment(
        self,
        payment_id: UUID,
        payload: RefundCreateRequest,
        *,
        actor: Actor,
        header_idempotency_key: Optional[str] = None,
        request_id: Optional[str] = None,
    ) -> RefundResponse:
        """
        Hoàn tiền toàn phần hoặc một phần cho giao dịch đã `SUCCEEDED`.
        Chỉ cho phép `MANAGER` và `ADMIN`. Idempotent theo `Idempotency-Key`.
        """
        idem_key = self.resolve_idempotency_key(
            header_idempotency_key, payload.idempotency_key
        )

        existing_refund = await self.repo.get_refund_by_idempotency_key(idem_key)
        if existing_refund:
            return RefundResponse.model_validate(existing_refund)

        payment = await self.repo.get_by_id(payment_id, for_update=True)
        if not payment:
            raise AppError(
                status_code=404,
                code="PAYMENT_NOT_FOUND",
                message="Không tìm thấy giao dịch thanh toán.",
            )

        if payment.status not in ("SUCCEEDED", "REFUNDED"):
            raise AppError(
                status_code=400,
                code="PAYMENT_NOT_REFUNDABLE",
                message="Chỉ có thể hoàn tiền cho giao dịch đã thanh toán thành công (SUCCEEDED).",
            )

        refund_amount = _quantize_money(payload.amount)
        already_refunded = _quantize_money(
            await self.repo.get_total_refunded_amount(payment.id)
        )
        new_total_refunded = already_refunded + refund_amount

        if new_total_refunded > _quantize_money(payment.amount):
            raise AppError(
                status_code=400,
                code="REFUND_EXCEEDS_PAID",
                message="Tổng số tiền hoàn vượt quá số tiền đã thu của giao dịch.",
                details={
                    "paid_amount": f"{payment.amount:.2f}",
                    "already_refunded": f"{already_refunded:.2f}",
                    "requested_refund": f"{refund_amount:.2f}",
                },
            )

        now = _utc_now()
        refund = Refund(
            payment_id=payment.id,
            amount=refund_amount,
            status="SUCCEEDED",
            idempotency_key=idem_key,
            reason=payload.reason,
            requested_by_user_id=actor.id,
            refunded_at=now,
        )
        await self.repo.add_refund(refund)

        await self.repo.add_event(
            PaymentEvent(
                payment_id=payment.id,
                event_type="REFUNDED",
                raw_payload={
                    "refund_id": str(refund.id),
                    "amount": f"{refund_amount:.2f}",
                    "reason": payload.reason,
                    "requested_by_user_id": str(actor.id),
                },
            )
        )

        if new_total_refunded == _quantize_money(payment.amount):
            payment.status = "REFUNDED"
            payment.updated_at = now
            await self.order_client.mark_refunded(
                order_id=payment.order_id,
                payment_id=payment.id,
                refund_id=refund.id,
                amount=refund_amount,
                reason=payload.reason,
                request_id=request_id,
            )

        await self.session.commit()
        return RefundResponse.model_validate(refund)

    async def list_refunds(
        self,
        *,
        status: Optional[str] = None,
        page: int = 1,
        limit: int = 20,
    ) -> RefundListResponse:
        rows, total = await self.repo.list_refunds(status=status, page=page, limit=limit)
        items = [
            RefundAdminItemResponse(
                id=refund.id,
                payment_id=refund.payment_id,
                amount=refund.amount,
                status=refund.status,
                idempotency_key=refund.idempotency_key,
                reason=refund.reason,
                requested_by_user_id=refund.requested_by_user_id,
                refunded_at=refund.refunded_at,
                created_at=refund.created_at,
                order_id=payment.order_id,
                order_code=payment.order_code,
                payment_method=payment.method,
                payment_status=payment.status,
            )
            for refund, payment in rows
        ]
        pages = ceil(total / limit) if total > 0 and limit > 0 else 0
        return RefundListResponse(
            items=items, total=total, page=page, limit=limit, pages=pages
        )

    async def complete_pending_refund(
        self,
        refund_id: UUID,
        payload: Optional[RefundCompleteRequest],
        *,
        actor: Actor,
        request_id: Optional[str] = None,
    ) -> RefundResponse:
        refund = await self.repo.get_refund_by_id(refund_id, for_update=True)
        if refund is None:
            raise AppError(
                status_code=404,
                code="REFUND_NOT_FOUND",
                message="Không tìm thấy yêu cầu hoàn tiền.",
            )
        if refund.status == "SUCCEEDED":
            return RefundResponse.model_validate(refund)
        if refund.status != "PENDING":
            raise AppError(
                status_code=409,
                code="INVALID_REFUND_STATUS",
                message=f"Yêu cầu hoàn tiền đang ở trạng thái {refund.status}, không thể xác nhận.",
            )

        payment = await self.repo.get_by_id(refund.payment_id, for_update=True)
        if payment is None:
            raise AppError(
                status_code=404,
                code="PAYMENT_NOT_FOUND",
                message="Không tìm thấy giao dịch gốc của yêu cầu hoàn tiền.",
            )

        now = _utc_now()
        refund.status = "SUCCEEDED"
        refund.refunded_at = now
        refund.requested_by_user_id = actor.id
        bank_ref = (payload.bank_reference or "").strip() if payload else ""
        note = (payload.note or "").strip() if payload else ""
        extra_parts = []
        if bank_ref:
            extra_parts.append(f"Mã GD hoàn: {bank_ref}")
        if note:
            extra_parts.append(note)
        if extra_parts:
            refund.reason = f"{refund.reason} | {'; '.join(extra_parts)}"

        await self.repo.add_event(
            PaymentEvent(
                payment_id=payment.id,
                event_type="REFUND_COMPLETED",
                raw_payload={
                    "refund_id": str(refund.id),
                    "amount": f"{refund.amount:.2f}",
                    "bank_reference": bank_ref or None,
                    "note": note or None,
                    "confirmed_by": str(actor.id),
                },
            )
        )

        already_refunded = _quantize_money(
            await self.repo.get_total_refunded_amount(payment.id)
        )
        if already_refunded >= _quantize_money(payment.amount):
            payment.status = "REFUNDED"
            payment.updated_at = now
            await self.order_client.mark_refunded(
                order_id=payment.order_id,
                payment_id=payment.id,
                refund_id=refund.id,
                amount=refund.amount,
                reason=refund.reason,
                request_id=request_id,
            )

        await self.session.commit()
        return RefundResponse.model_validate(refund)

    async def list_payments(
        self,
        *,
        order_id: Optional[UUID] = None,
        status: Optional[str] = None,
        method: Optional[str] = None,
        q: Optional[str] = None,
        from_date: Optional[datetime] = None,
        to_date: Optional[datetime] = None,
        page: int = 1,
        limit: int = 20,
    ) -> PaymentListResponse:
        """Tra cứu danh sách giao dịch thanh toán có lọc và phân trang."""
        items, total = await self.repo.list_payments(
            order_id=order_id,
            status=status,
            method=method,
            q=q,
            from_date=from_date,
            to_date=to_date,
            page=page,
            limit=limit,
        )
        pages = ceil(total / limit) if total > 0 else 1
        return PaymentListResponse(
            items=[to_payment_summary(p) for p in items],
            total=total,
            page=page,
            limit=limit,
            pages=pages,
        )

    async def get_payment_detail(self, payment_id: UUID) -> PaymentResponse:
        """Lấy chi tiết giao dịch thanh toán kèm danh sách hoàn tiền và nhật ký sự kiện."""
        payment = await self.repo.get_by_id(payment_id)
        if not payment:
            raise AppError(
                status_code=404,
                code="PAYMENT_NOT_FOUND",
                message="Không tìm thấy giao dịch thanh toán.",
            )
        return to_payment_response(payment)

    async def list_payment_events(
        self, payment_id: UUID
    ) -> List[PaymentEventResponse]:
        """Lấy danh sách sự kiện của một giao dịch thanh toán."""
        payment = await self.repo.get_by_id(payment_id)
        if not payment:
            raise AppError(
                status_code=404,
                code="PAYMENT_NOT_FOUND",
                message="Không tìm thấy giao dịch thanh toán.",
            )
        events = await self.repo.list_events_by_payment_id(payment_id)
        return [PaymentEventResponse.model_validate(e) for e in events]
