"""
Module: app.services.notification_service (Order Service)
Nhiệm vụ: Quản lý Transactional Outbox thông báo thanh toán thành công (idempotent
          theo `payment_id`) và API truy vấn/đánh dấu đã đọc bảng `notifications`.
"""

from datetime import datetime, timezone
from decimal import Decimal
import logging
from math import ceil
from typing import Any, Dict, Optional
from uuid import UUID

from sqlalchemy import and_, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.exceptions import AppError
from app.models.notification import Notification, NotificationOutbox
from app.models.order import Order
from app.schemas.notification import (
    MarkAllReadResponse,
    NotificationListResponse,
    NotificationResponse,
)

logger = logging.getLogger("order-service.notifications")


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _to_notification_response(row: Notification) -> NotificationResponse:
    return NotificationResponse(
        id=row.id,
        kind=row.kind,
        title=row.title,
        message=row.message,
        data=row.data,
        read=row.read_at is not None,
        read_at=row.read_at,
        created_at=row.created_at,
    )


class NotificationService:
    """Dịch vụ enqueue outbox trong transaction và quản lý thông báo in-app."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def enqueue_payment_succeeded_in_tx(
        self,
        *,
        order: Order,
        payment_id: UUID,
        amount: Decimal,
        method: str,
        provider_transaction_id: Optional[str],
        paid_at: datetime,
    ) -> int:
        """
        Ghi sự kiện `PAYMENT_SUCCEEDED` vào `notification_outbox` ngay trong cùng
        transaction với `mark_order_paid` (Transactional Outbox Pattern).
        - Idempotent tuyệt đối qua `dedupe_key = f"{channel}:payment:{payment_id}"`.
        - Chỉ hỗ trợ `IN_APP` (nếu có `customer_id`) và `EMAIL` (nếu khách có `email`).
        Trả về số dòng outbox mới được tạo.
        """
        customer = order.customer
        payload: Dict[str, Any] = {
            "order_id": str(order.id),
            "order_code": order.order_code,
            "payment_id": str(payment_id),
            "amount": f"{Decimal(amount):.2f}",
            "method": method,
            "provider_transaction_id": provider_transaction_id,
            "paid_at": paid_at.isoformat(),
            "subtotal": f"{order.subtotal:.2f}",
            "discount_amount": f"{order.discount_amount:.2f}",
            "shipping_fee": f"{order.shipping_fee:.2f}",
            "total_amount": f"{order.total_amount:.2f}",
            "points_earned": int(order.points_earned or 0),
            "loyalty_points_balance": (
                int(customer.loyalty_points) if customer is not None else None
            ),
            "customer_tier": customer.tier if customer is not None else None,
            "customer_name": customer.full_name if customer is not None else None,
            "customer_email": (
                customer.email.strip()
                if customer is not None and customer.email
                else None
            ),
            "customer_user_id": (
                str(customer.user_id)
                if customer is not None and customer.user_id is not None
                else None
            ),
            "items": [
                {
                    "name": item.product_name_snapshot,
                    "sku": item.product_sku_snapshot,
                    "unit": item.unit_snapshot,
                    "quantity": f"{item.quantity:.3f}",
                    "unit_price": f"{item.unit_price_snapshot:.2f}",
                    "line_total": f"{item.line_total:.2f}",
                }
                for item in (order.items or [])
            ],
        }

        channels = []
        if order.customer_id is not None:
            channels.append("IN_APP")
        if payload["customer_email"]:
            channels.append("EMAIL")

        created_count = 0
        now = _utc_now()
        for channel in channels:
            dedupe_key = f"{channel}:payment:{payment_id}"
            try:
                async with self.session.begin_nested():
                    self.session.add(
                        NotificationOutbox(
                            event_type="PAYMENT_SUCCEEDED",
                            channel=channel,
                            dedupe_key=dedupe_key,
                            order_id=order.id,
                            customer_id=order.customer_id,
                            payload=payload,
                            status="PENDING",
                            attempts=0,
                            next_attempt_at=now,
                        )
                    )
                    await self.session.flush()
                created_count += 1
            except IntegrityError:
                logger.info(
                    "Bỏ qua outbox trùng lặp dedupe_key=%s (idempotent).", dedupe_key
                )
        return created_count

    async def _enqueue_outbox_entry(
        self,
        *,
        event_type: str,
        channel: str,
        dedupe_key: str,
        order_id: UUID,
        customer_id: Optional[UUID],
        payload: Dict[str, Any],
    ) -> int:
        try:
            async with self.session.begin_nested():
                self.session.add(
                    NotificationOutbox(
                        event_type=event_type,
                        channel=channel,
                        dedupe_key=dedupe_key,
                        order_id=order_id,
                        customer_id=customer_id,
                        payload=payload,
                        status="PENDING",
                        attempts=0,
                        next_attempt_at=_utc_now(),
                    )
                )
                await self.session.flush()
            return 1
        except IntegrityError:
            logger.info(
                "Bỏ qua outbox trùng lặp dedupe_key=%s (idempotent).", dedupe_key
            )
            return 0

    async def enqueue_late_payment_restored_in_tx(
        self,
        *,
        order: Order,
        payment_id: UUID,
        amount: Decimal,
        method: str,
        provider_transaction_id: Optional[str],
        paid_at: datetime,
    ) -> int:
        """Thông báo cho khách khi thanh toán đến muộn nhưng đơn được khôi phục PAID."""
        customer = order.customer
        payload: Dict[str, Any] = {
            "order_id": str(order.id),
            "order_code": order.order_code,
            "payment_id": str(payment_id),
            "amount": f"{Decimal(amount):.2f}",
            "method": method,
            "provider_transaction_id": provider_transaction_id,
            "paid_at": paid_at.isoformat(),
            "points_earned": int(order.points_earned or 0),
            "customer_name": customer.full_name if customer is not None else None,
            "customer_email": (
                customer.email.strip()
                if customer is not None and customer.email
                else None
            ),
            "customer_user_id": (
                str(customer.user_id)
                if customer is not None and customer.user_id is not None
                else None
            ),
        }
        created = 0
        if order.customer_id is not None:
            created += await self._enqueue_outbox_entry(
                event_type="LATE_PAYMENT_RESTORED",
                channel="IN_APP",
                dedupe_key=f"IN_APP:late_restored:{payment_id}",
                order_id=order.id,
                customer_id=order.customer_id,
                payload=payload,
            )
        if payload["customer_email"]:
            created += await self._enqueue_outbox_entry(
                event_type="LATE_PAYMENT_RESTORED",
                channel="EMAIL",
                dedupe_key=f"EMAIL:late_restored:{payment_id}",
                order_id=order.id,
                customer_id=order.customer_id,
                payload=payload,
            )
        return created

    async def enqueue_late_payment_refund_pending_in_tx(
        self,
        *,
        order: Order,
        payment_id: UUID,
        amount: Decimal,
        reason: str,
    ) -> int:
        """Thông báo cho khách khi thanh toán đến muộn và hệ thống cần hoàn tiền."""
        customer = order.customer
        payload: Dict[str, Any] = {
            "order_id": str(order.id),
            "order_code": order.order_code,
            "payment_id": str(payment_id),
            "amount": f"{Decimal(amount):.2f}",
            "reason": reason,
            "customer_name": customer.full_name if customer is not None else None,
            "customer_email": (
                customer.email.strip()
                if customer is not None and customer.email
                else None
            ),
            "customer_user_id": (
                str(customer.user_id)
                if customer is not None and customer.user_id is not None
                else None
            ),
        }
        created = 0
        if order.customer_id is not None:
            created += await self._enqueue_outbox_entry(
                event_type="LATE_PAYMENT_REFUND",
                channel="IN_APP",
                dedupe_key=f"IN_APP:late_refund:{payment_id}",
                order_id=order.id,
                customer_id=order.customer_id,
                payload=payload,
            )
        if payload["customer_email"]:
            created += await self._enqueue_outbox_entry(
                event_type="LATE_PAYMENT_REFUND",
                channel="EMAIL",
                dedupe_key=f"EMAIL:late_refund:{payment_id}",
                order_id=order.id,
                customer_id=order.customer_id,
                payload=payload,
            )
        return created

    async def enqueue_manager_alert_in_tx(
        self,
        *,
        order: Order,
        payment_id: UUID,
        amount: Decimal,
        case_id: UUID,
        reason: str,
    ) -> int:
        """Gửi email cảnh báo tới danh sách `MANAGER_ALERT_EMAILS` (nếu có cấu hình)."""
        raw = (settings.MANAGER_ALERT_EMAILS or "").strip()
        if not raw:
            return 0
        recipients = [addr.strip() for addr in raw.split(",") if addr.strip()]
        created = 0
        for idx, recipient in enumerate(recipients):
            created += await self._enqueue_outbox_entry(
                event_type="MANAGER_LATE_PAYMENT",
                channel="EMAIL",
                dedupe_key=f"EMAIL:mgr_alert:{payment_id}:{idx}",
                order_id=order.id,
                customer_id=order.customer_id,
                payload={
                    "order_id": str(order.id),
                    "order_code": order.order_code,
                    "payment_id": str(payment_id),
                    "case_id": str(case_id),
                    "amount": f"{Decimal(amount):.2f}",
                    "reason": reason,
                    "recipient_email": recipient,
                },
            )
        return created

    async def list_for_user(
        self,
        *,
        user_id: UUID,
        unread_only: bool = False,
        page: int = 1,
        limit: int = 20,
    ) -> NotificationListResponse:
        """Lấy danh sách thông báo in-app thuộc `user_id` kèm số lượng chưa đọc."""
        base_filter = [Notification.user_id == user_id]
        unread_count = int(
            (
                await self.session.execute(
                    select(func.count(Notification.id)).where(
                        and_(*base_filter, Notification.read_at.is_(None))
                    )
                )
            ).scalar_one()
        )

        filters = list(base_filter)
        if unread_only:
            filters.append(Notification.read_at.is_(None))

        total = int(
            (
                await self.session.execute(
                    select(func.count(Notification.id)).where(and_(*filters))
                )
            ).scalar_one()
        )
        offset = max(0, (page - 1) * limit)
        rows = (
            await self.session.execute(
                select(Notification)
                .where(and_(*filters))
                .order_by(Notification.created_at.desc())
                .offset(offset)
                .limit(limit)
            )
        ).scalars().all()

        return NotificationListResponse(
            items=[_to_notification_response(r) for r in rows],
            total=total,
            unread_count=unread_count,
            page=page,
            limit=limit,
            pages=max(1, ceil(total / limit)) if total > 0 else 1,
        )

    async def mark_read(
        self, *, notification_id: UUID, user_id: UUID
    ) -> NotificationResponse:
        """Đánh dấu đã đọc một thông báo thuộc `user_id`."""
        row = (
            await self.session.execute(
                select(Notification).where(
                    and_(
                        Notification.id == notification_id,
                        Notification.user_id == user_id,
                    )
                )
            )
        ).scalar_one_or_none()
        if row is None:
            raise AppError(
                status_code=404,
                code="NOTIFICATION_NOT_FOUND",
                message="Không tìm thấy thông báo.",
            )
        if row.read_at is None:
            row.read_at = _utc_now()
            await self.session.commit()
            await self.session.refresh(row)
        return _to_notification_response(row)

    async def mark_all_read(self, *, user_id: UUID) -> MarkAllReadResponse:
        """Đánh dấu đã đọc tất cả thông báo chưa đọc của `user_id`."""
        result = await self.session.execute(
            update(Notification)
            .where(
                and_(
                    Notification.user_id == user_id,
                    Notification.read_at.is_(None),
                )
            )
            .values(read_at=_utc_now())
        )
        await self.session.commit()
        return MarkAllReadResponse(updated_count=int(result.rowcount or 0))
