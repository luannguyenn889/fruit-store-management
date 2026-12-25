"""
Module: app.workers.notification_worker (Order Service)
Nhiệm vụ: Worker nền xử lý hàng đợi `notification_outbox` (IN_APP và EMAIL qua Gmail SMTP).
          - Phục hồi các bản ghi kẹt `PROCESSING` quá 10 phút khi worker crash.
          - Dùng `SELECT ... FOR UPDATE SKIP LOCKED` trên PostgreSQL (tương thích SQLite).
          - Retry với exponential backoff `min(2^attempts * 30s, 3600s)`, vượt
            `NOTIFY_MAX_ATTEMPTS` đánh dấu `FAILED`.
"""

import asyncio
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import logging
from typing import Dict, List
from uuid import UUID

from sqlalchemy import and_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.email import send_notification_email, send_payment_receipt_email
from app.models.notification import Notification, NotificationOutbox

logger = logging.getLogger("order-service.notification-worker")

STALE_PROCESSING_MINUTES = 10


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _supports_row_lock(session: AsyncSession) -> bool:
    bind = session.bind
    dialect_name = bind.dialect.name if bind is not None else ""
    return "sqlite" not in dialect_name.lower()


def _fmt_vnd(value: object) -> str:
    try:
        amount = Decimal(str(value or "0"))
    except Exception:
        amount = Decimal("0")
    return f"{int(round(amount)):,}".replace(",", ".") + " đ"


def _build_in_app_copy(event_type: str, payload: dict) -> tuple[str, str]:
    order_code = str(payload.get("order_code") or "")
    amount_text = _fmt_vnd(payload.get("amount") or payload.get("total_amount"))
    points_earned = int(payload.get("points_earned") or 0)
    if event_type == "LATE_PAYMENT_RESTORED":
        title = f"Đã khôi phục đơn {order_code}"
        message = (
            f"Đã ghi nhận {amount_text} cho đơn {order_code} sau thời gian đếm ngược. "
            f"Đơn hàng đã được giữ lại hàng và chuyển sang Đã thanh toán."
        )
        return title, message
    if event_type == "LATE_PAYMENT_REFUND":
        reason = str(payload.get("reason") or "Đơn đã hết hạn hoặc hết tồn kho.")
        title = f"Yêu cầu hoàn tiền đơn {order_code}"
        message = (
            f"Đã ghi nhận {amount_text} cho đơn {order_code} nhưng không thể khôi phục ({reason}). "
            f"Chúng tôi sẽ hoàn lại tiền trong vòng 24 giờ."
        )
        return title, message
    title = f"Thanh toán thành công đơn {order_code}"
    if points_earned > 0:
        message = (
            f"Đã ghi nhận {amount_text} cho đơn {order_code}. "
            f"Bạn được cộng +{points_earned} điểm tích lũy!"
        )
    else:
        message = f"Đã ghi nhận thanh toán {amount_text} cho đơn {order_code}."
    return title, message


async def process_pending_outbox_batch(
    session: AsyncSession, batch_size: int = 20
) -> Dict[str, int]:
    """
    Lấy tối đa `batch_size` bản ghi `PENDING` đến hạn và gửi thông báo:
    - `IN_APP`: chèn vào bảng `notifications` (idempotent theo `dedupe_key`).
    - `EMAIL`: gọi `send_payment_receipt_email` qua `asyncio.to_thread`.
    """
    stats: Dict[str, int] = {"sent": 0, "skipped": 0, "retried": 0, "failed": 0}
    now = _utc_now()
    stale_cutoff = now - timedelta(minutes=STALE_PROCESSING_MINUTES)

    # A. Phục hồi bản ghi bị kẹt PROCESSING do tiến trình trước crash
    await session.execute(
        update(NotificationOutbox)
        .where(
            and_(
                NotificationOutbox.status == "PROCESSING",
                NotificationOutbox.updated_at <= stale_cutoff,
            )
        )
        .values(status="PENDING", updated_at=now)
    )
    await session.commit()

    # B. Claim batch ngoài transaction gửi SMTP
    stmt = (
        select(NotificationOutbox)
        .where(
            and_(
                NotificationOutbox.status == "PENDING",
                NotificationOutbox.next_attempt_at <= now,
            )
        )
        .order_by(NotificationOutbox.created_at.asc())
        .limit(batch_size)
    )
    if _supports_row_lock(session):
        stmt = stmt.with_for_update(skip_locked=True)

    claimed: List[NotificationOutbox] = list((await session.execute(stmt)).scalars().all())
    if not claimed:
        return stats

    claimed_ids = [row.id for row in claimed]
    await session.execute(
        update(NotificationOutbox)
        .where(NotificationOutbox.id.in_(claimed_ids))
        .values(status="PROCESSING", updated_at=now)
    )
    await session.commit()

    # C. Xử lý từng bản ghi
    for row in claimed:
        payload = dict(row.payload or {})
        try:
            if row.channel == "IN_APP":
                if row.customer_id is None:
                    row.status = "SKIPPED"
                    row.last_error = "Không có customer_id để tạo thông báo in-app."
                    row.processed_at = _utc_now()
                    stats["skipped"] += 1
                else:
                    raw_uid = payload.get("customer_user_id")
                    user_uuid = UUID(str(raw_uid)) if raw_uid else None
                    title, message = _build_in_app_copy(row.event_type, payload)
                    try:
                        async with session.begin_nested():
                            session.add(
                                Notification(
                                    customer_id=row.customer_id,
                                    user_id=user_uuid,
                                    kind=row.event_type,
                                    title=title,
                                    message=message,
                                    data={
                                        "order_id": payload.get("order_id"),
                                        "order_code": payload.get("order_code"),
                                        "payment_id": payload.get("payment_id"),
                                        "amount": payload.get("amount"),
                                        "points_earned": payload.get("points_earned", 0),
                                    },
                                    dedupe_key=row.dedupe_key,
                                )
                            )
                            await session.flush()
                    except IntegrityError:
                        logger.info(
                            "Thông báo in-app %s đã tồn tại (idempotent).",
                            row.dedupe_key,
                        )
                    row.status = "SENT"
                    row.last_error = None
                    row.processed_at = _utc_now()
                    stats["sent"] += 1
            elif row.channel == "EMAIL":
                if row.event_type == "PAYMENT_SUCCEEDED":
                    sent = await asyncio.to_thread(send_payment_receipt_email, payload)
                else:
                    sent = await asyncio.to_thread(
                        send_notification_email, row.event_type, payload
                    )
                if sent:
                    row.status = "SENT"
                    row.last_error = None
                    row.processed_at = _utc_now()
                    stats["sent"] += 1
                else:
                    row.status = "SKIPPED"
                    row.last_error = "SMTP chưa được cấu hình hoặc thiếu email khách hàng."
                    row.processed_at = _utc_now()
                    stats["skipped"] += 1
            else:
                row.status = "SKIPPED"
                row.last_error = f"Kênh không được hỗ trợ: {row.channel}"
                row.processed_at = _utc_now()
                stats["skipped"] += 1
        except Exception as exc:
            row.attempts = int(row.attempts or 0) + 1
            row.last_error = str(exc)[:1000]
            finish_now = _utc_now()
            if row.attempts >= settings.NOTIFY_MAX_ATTEMPTS:
                row.status = "FAILED"
                row.processed_at = finish_now
                stats["failed"] += 1
                logger.exception(
                    "Outbox %s thất bại vĩnh viễn sau %d lần thử: %s",
                    row.dedupe_key,
                    row.attempts,
                    exc,
                )
            else:
                delay_seconds = min((2 ** row.attempts) * 30, 3600)
                row.status = "PENDING"
                row.next_attempt_at = finish_now + timedelta(seconds=delay_seconds)
                stats["retried"] += 1
                logger.warning(
                    "Outbox %s lỗi lần %d, thử lại sau %ds: %s",
                    row.dedupe_key,
                    row.attempts,
                    delay_seconds,
                    exc,
                )

        row.updated_at = _utc_now()
        session.add(row)
        await session.commit()

    return stats
