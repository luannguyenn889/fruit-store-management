"""
Module: app.api.v1.orders (Order Service)
Nhiệm vụ: Mở các REST API endpoints cho phân hệ Đơn hàng (`orders`) của Thành viên 2
          (tiền tố `/api/v1/orders`):
          - Nghiệp vụ công khai qua Gateway (yêu cầu JWT + `X-Internal-Key`):
            + `POST /orders`: Tạo đơn POS/ONLINE kèm `Idempotency-Key`, snapshot Catalog
              và giữ hàng FEFO bên Inventory.
            + `GET /orders`: Danh sách đơn hàng có lọc kênh/trạng thái/ngày/từ khóa và phân trang.
            + `GET /orders/{order_id}` & `GET /orders/{order_id}/history`: Chi tiết & lịch sử đơn.
            + `PATCH /orders/{order_id}/status`: Chuyển trạng thái hợp lệ (`STAFF`, `MANAGER`, `ADMIN`).
            + `POST /orders/{order_id}/cancel`: Hủy đơn & giải phóng giữ hàng (`reason` bắt buộc).
            + `POST /orders/expire-overdue`: Dọn đơn quá hạn TTL 15 phút (`MANAGER`, `ADMIN`).
          - Nghiệp vụ nội bộ service-to-service (Gateway chặn từ ngoài, chỉ yêu cầu `X-Internal-Key`):
            + `GET /orders/internal/{order_id}`
            + `POST /orders/internal/{order_id}/mark-paid`
            + `POST /orders/internal/{order_id}/mark-failed`
            + `POST /orders/internal/{order_id}/mark-refunded`
"""

import asyncio
from datetime import date
import json
import time
from typing import AsyncIterator, List, Optional
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query, Request, status
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import settings
from app.core.deps import Actor, require_roles, verify_internal_key
from app.db.session import get_db, get_session_factory
from app.schemas.order import (
    ExpireOverdueOrdersResponse,
    InternalMarkFailedRequest,
    InternalMarkPaidRequest,
    InternalMarkRefundedRequest,
    OrderCancelRequest,
    OrderCreateRequest,
    OrderDetailResponse,
    OrderLimitSettingsResponse,
    OrderLimitSettingsUpdate,
    OrderListResponse,
    OrderStatusHistoryResponse,
    OrderStatusUpdateRequest,
    ReconciliationCaseListResponse,
    ReconciliationCaseResponse,
    ReconciliationResolveRequest,
    ReorderPreviewResponse,
)
from app.services.order_event_bus import order_event_bus
from app.services.order_limit_service import OrderLimitService
from app.services.order_service import OrderService

require_order_read_or_create = require_roles("STAFF", "MANAGER", "ADMIN", "CUSTOMER")
require_order_staff_write = require_roles("STAFF", "MANAGER", "ADMIN")
require_order_admin_ops = require_roles("MANAGER", "ADMIN")

router = APIRouter(
    prefix="/orders",
    tags=["Orders"],
    dependencies=[Depends(verify_internal_key)],
)


def _extract_request_id(request: Request) -> Optional[str]:
    """Lấy `X-Request-ID` từ request hiện tại để truyền tiếp qua các service liên quan."""
    return getattr(request.state, "request_id", None) or request.headers.get("x-request-id")


# =============================================================================
# 1. CÁC ENDPOINT TĨNH & NỘI BỘ ORDER <-> PAYMENT (ĐĂNG KÝ TRƯỚC /{order_id})
# =============================================================================
@router.get(
    "/limits",
    response_model=OrderLimitSettingsResponse,
    summary="Lấy cấu hình giới hạn đơn hàng hiện hành",
)
async def get_order_limits(
    _actor: Actor = Depends(require_order_read_or_create),
    session: AsyncSession = Depends(get_db),
) -> OrderLimitSettingsResponse:
    """Cho phép Frontend cảnh báo sớm trần tiền/SKU/khối lượng cho khách hàng & thu ngân."""
    service = OrderLimitService(session)
    return await service.get_settings_response()


@router.put(
    "/limits",
    response_model=OrderLimitSettingsResponse,
    summary="Cập nhật cấu hình giới hạn đơn hàng (MANAGER/ADMIN)",
)
async def update_order_limits(
    payload: OrderLimitSettingsUpdate,
    actor: Actor = Depends(require_order_admin_ops),
    session: AsyncSession = Depends(get_db),
) -> OrderLimitSettingsResponse:
    """Quản lý hoặc Admin chỉnh sửa trần giá trị, số SKU, khối lượng và đơn chờ thanh toán."""
    service = OrderLimitService(session)
    return await service.update_settings(payload=payload, actor=actor)


@router.post(
    "/expire-overdue",
    response_model=ExpireOverdueOrdersResponse,
    summary="Dọn các đơn PENDING_PAYMENT quá hạn TTL 15 phút và giải phóng tồn kho",
)
async def expire_overdue_orders(
    request: Request,
    actor: Actor = Depends(require_order_admin_ops),
    session: AsyncSession = Depends(get_db),
) -> ExpireOverdueOrdersResponse:
    """Chuyển các đơn chưa thanh toán quá hạn sang EXPIRED và nhả giữ hàng bên Inventory."""
    service = OrderService(session)
    return await service.expire_overdue_orders(
        actor_id=actor.id,
        request_id=_extract_request_id(request),
    )


@router.get(
    "/internal/{order_id}",
    response_model=OrderDetailResponse,
    tags=["Orders Internal Sync"],
    summary="[Internal] Lấy chi tiết đơn hàng phục vụ Payment Service xác thực số tiền",
)
async def get_order_internal(
    order_id: UUID,
    session: AsyncSession = Depends(get_db),
) -> OrderDetailResponse:
    """Endpoint nội bộ chỉ yêu cầu `X-Internal-Key` để Payment Service tra cứu đơn."""
    service = OrderService(session)
    return await service.get_order_internal(order_id=order_id)


@router.post(
    "/internal/{order_id}/mark-paid",
    response_model=OrderDetailResponse,
    tags=["Orders Internal Sync"],
    summary="[Internal] Đánh dấu đơn đã thanh toán & commit xuất kho FEFO",
)
async def mark_order_paid_internal(
    order_id: UUID,
    payload: InternalMarkPaidRequest,
    request: Request,
    session: AsyncSession = Depends(get_db),
) -> OrderDetailResponse:
    """Payment Service gọi khi giao dịch SUCCEEDED; gọi Inventory commit và đặt PAID."""
    service = OrderService(session)
    return await service.mark_order_paid(
        order_id=order_id,
        payload=payload,
        request_id=_extract_request_id(request),
    )


@router.post(
    "/internal/{order_id}/mark-failed",
    response_model=OrderDetailResponse,
    tags=["Orders Internal Sync"],
    summary="[Internal] Đánh dấu thanh toán thất bại & giải phóng giữ hàng FEFO",
)
async def mark_order_failed_internal(
    order_id: UUID,
    payload: InternalMarkFailedRequest,
    request: Request,
    session: AsyncSession = Depends(get_db),
) -> OrderDetailResponse:
    """Payment Service gọi khi giao dịch FAILED; nhả kho bên Inventory và hủy đơn."""
    service = OrderService(session)
    return await service.mark_order_failed(
        order_id=order_id,
        payload=payload,
        request_id=_extract_request_id(request),
    )


@router.post(
    "/internal/{order_id}/mark-refunded",
    response_model=OrderDetailResponse,
    tags=["Orders Internal Sync"],
    summary="[Internal] Đánh dấu đơn hàng đã hoàn tiền toàn phần",
)
async def mark_order_refunded_internal(
    order_id: UUID,
    payload: InternalMarkRefundedRequest,
    session: AsyncSession = Depends(get_db),
) -> OrderDetailResponse:
    """Payment Service gọi khi hoàn tất hoàn toàn bộ tiền cho đơn hàng."""
    service = OrderService(session)
    return await service.mark_order_refunded(order_id=order_id, payload=payload)


# =============================================================================
# 2. CÁC ENDPOINT NGHIỆP VỤ ĐƠN HÀNG QUA GATEWAY (FR-D01..D08, D11)
# =============================================================================
@router.post(
    "",
    response_model=OrderDetailResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Tạo đơn hàng POS hoặc ONLINE (Idempotency-Key, snapshot Catalog, giữ kho FEFO)",
)
async def create_order(
    request: Request,
    payload: OrderCreateRequest,
    idempotency_key_header: Optional[str] = Header(
        default=None, alias="Idempotency-Key"
    ),
    actor: Actor = Depends(require_order_read_or_create),
    session: AsyncSession = Depends(get_db),
) -> OrderDetailResponse:
    """Tạo mới đơn hàng và giữ kho theo FEFO; gọi lặp cùng key trả lại đơn cũ."""
    service = OrderService(session)
    return await service.create_order(
        payload=payload,
        actor=actor,
        header_idempotency_key=idempotency_key_header,
        request_id=_extract_request_id(request),
    )


@router.get(
    "",
    response_model=OrderListResponse,
    summary="Danh sách đơn hàng (lọc kênh, trạng thái, ngày, từ khóa và phân trang)",
)
async def list_orders(
    channel: Optional[str] = Query(default=None, description="Lọc kênh: POS hoặc ONLINE"),
    status_filter: Optional[str] = Query(
        default=None, alias="status", description="Lọc theo trạng thái đơn hàng"
    ),
    payment_status: Optional[str] = Query(
        default=None, description="Lọc theo trạng thái thanh toán"
    ),
    customer_id: Optional[UUID] = Query(
        default=None, description="Lọc theo UUID khách hàng"
    ),
    from_date: Optional[date] = Query(
        default=None, description="Lọc từ ngày tạo (YYYY-MM-DD)"
    ),
    to_date: Optional[date] = Query(
        default=None, description="Lọc đến ngày tạo (YYYY-MM-DD)"
    ),
    search: Optional[str] = Query(
        default=None, description="Tìm theo mã đơn, tên khách hoặc SĐT"
    ),
    q: Optional[str] = Query(
        default=None, description="Bí danh từ khóa tìm kiếm"
    ),
    page: int = Query(default=1, ge=1, description="Số trang (bắt đầu từ 1)"),
    limit: int = Query(default=20, ge=1, le=100, description="Số bản ghi mỗi trang"),
    actor: Actor = Depends(require_order_read_or_create),
    session: AsyncSession = Depends(get_db),
) -> OrderListResponse:
    """Tra cứu danh sách đơn hàng; CUSTOMER chỉ thấy đơn thuộc về mình."""
    service = OrderService(session)
    keyword = search if search is not None else q
    return await service.list_orders(
        actor=actor,
        channel=channel,
        status=status_filter,
        payment_status=payment_status,
        customer_id=customer_id,
        from_date=from_date,
        to_date=to_date,
        search=keyword,
        page=page,
        limit=limit,
    )


def _format_sse(event_name: str, data: dict) -> bytes:
    return f"event: {event_name}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n".encode(
        "utf-8"
    )


def _order_snapshot_payload(order: OrderDetailResponse) -> dict:
    return {
        "order_id": str(order.id),
        "order_code": order.order_code,
        "status": order.status,
        "payment_status": order.payment_status,
        "total_amount": f"{order.total_amount:.2f}",
        "points_earned": int(order.points_earned or 0),
    }


@router.get(
    "/{order_id}/events",
    summary="Luồng SSE theo dõi trạng thái thanh toán đơn hàng theo thời gian thực",
)
async def stream_order_events(
    order_id: UUID,
    request: Request,
    actor: Actor = Depends(require_order_read_or_create),
    session_factory: async_sessionmaker[AsyncSession] = Depends(get_session_factory),
) -> StreamingResponse:
    """
    Mở luồng SSE đẩy sự kiện `order_paid` / `order_failed` / `order_closed` ngay khi commit
    thông qua `OrderEventBus` in-process, kèm kiểm tra lại DB định kỳ làm lưới an toàn.
    Luôn mở/đóng session DB ngắn hạn để không chiếm connection pool khi giữ stream lâu.
    """
    queue = order_event_bus.subscribe(order_id)
    try:
        async with session_factory() as session:
            order = await OrderService(session).get_order(order_id=order_id, actor=actor)
    except Exception:
        order_event_bus.unsubscribe(order_id, queue)
        raise

    snapshot = _order_snapshot_payload(order)

    async def event_generator() -> AsyncIterator[bytes]:
        deadline = time.monotonic() + settings.ORDER_EVENTS_MAX_SECONDS
        try:
            yield _format_sse("snapshot", snapshot)

            if snapshot["payment_status"] == "PAID":
                yield _format_sse("order_paid", {**snapshot, "type": "order_paid"})
                return
            if snapshot["status"] in ("CANCELLED", "EXPIRED") or snapshot[
                "payment_status"
            ] == "FAILED":
                yield _format_sse("order_closed", {**snapshot, "type": "order_closed"})
                return

            while time.monotonic() < deadline:
                if await request.is_disconnected():
                    return
                timeout = max(
                    0.5,
                    min(
                        float(settings.ORDER_EVENTS_HEARTBEAT_SECONDS),
                        deadline - time.monotonic(),
                    ),
                )
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=timeout)
                    event_type = str(event.get("type") or "order_updated")
                    yield _format_sse(event_type, event)
                    if event_type in ("order_paid", "order_failed", "order_closed"):
                        return
                except TimeoutError:
                    yield b": ping\n\n"
                    async with session_factory() as poll_session:
                        latest = await OrderService(poll_session).get_order(
                            order_id=order_id, actor=actor
                        )
                    latest_data = _order_snapshot_payload(latest)
                    if latest_data["payment_status"] == "PAID":
                        yield _format_sse(
                            "order_paid", {**latest_data, "type": "order_paid"}
                        )
                        return
                    if (
                        latest_data["status"] in ("CANCELLED", "EXPIRED")
                        or latest_data["payment_status"] == "FAILED"
                    ):
                        yield _format_sse(
                            "order_closed", {**latest_data, "type": "order_closed"}
                        )
                        return
        finally:
            order_event_bus.unsubscribe(order_id, queue)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


@router.get(
    "/reconciliation-cases",
    response_model=ReconciliationCaseListResponse,
    summary="Danh sách hồ sơ đối soát thanh toán đến muộn (MANAGER/ADMIN)",
)
async def list_reconciliation_cases(
    status_filter: Optional[str] = Query(default=None, alias="status"),
    resolution: Optional[str] = Query(default=None),
    page: int = Query(default=1, ge=1),
    limit: int = Query(default=20, ge=1, le=100),
    _actor: Actor = Depends(require_order_admin_ops),
    session: AsyncSession = Depends(get_db),
) -> ReconciliationCaseListResponse:
    """Tra cứu các case đối soát thanh toán đến muộn (mặc định lọc OPEN ở UI)."""
    service = OrderService(session)
    return await service.list_reconciliation_cases(
        status=status_filter, resolution=resolution, page=page, limit=limit
    )


@router.post(
    "/reconciliation-cases/{case_id}/resolve",
    response_model=ReconciliationCaseResponse,
    summary="Đánh dấu đã xử lý thủ công hồ sơ đối soát (MANAGER/ADMIN)",
)
async def resolve_reconciliation_case(
    case_id: UUID,
    payload: ReconciliationResolveRequest,
    actor: Actor = Depends(require_order_admin_ops),
    session: AsyncSession = Depends(get_db),
) -> ReconciliationCaseResponse:
    service = OrderService(session)
    return await service.resolve_reconciliation_case(
        case_id=case_id, payload=payload, actor=actor
    )


@router.get(
    "/{order_id}/reorder-preview",
    response_model=ReorderPreviewResponse,
    summary="Xem trước tồn kho và giá hiện tại để đặt lại đơn hàng cũ",
)
async def reorder_preview(
    order_id: UUID,
    request: Request,
    actor: Actor = Depends(require_order_read_or_create),
    session: AsyncSession = Depends(get_db),
) -> ReorderPreviewResponse:
    service = OrderService(session)
    return await service.get_reorder_preview(
        order_id=order_id,
        actor=actor,
        request_id=_extract_request_id(request),
    )


@router.get(
    "/{order_id}",
    response_model=OrderDetailResponse,
    summary="Xem chi tiết đơn hàng kèm dòng hàng snapshot và lịch sử trạng thái",
)
async def get_order(
    order_id: UUID,
    actor: Actor = Depends(require_order_read_or_create),
    session: AsyncSession = Depends(get_db),
) -> OrderDetailResponse:
    """Xem chi tiết đơn hàng theo UUID; CUSTOMER không xem được đơn của người khác."""
    service = OrderService(session)
    return await service.get_order(order_id=order_id, actor=actor)


@router.get(
    "/{order_id}/history",
    response_model=List[OrderStatusHistoryResponse],
    summary="Xem lịch sử thay đổi trạng thái của đơn hàng",
)
async def get_order_history(
    order_id: UUID,
    actor: Actor = Depends(require_order_read_or_create),
    session: AsyncSession = Depends(get_db),
) -> List[OrderStatusHistoryResponse]:
    """Lấy danh sách nhật ký chuyển trạng thái của đơn hàng."""
    service = OrderService(session)
    return await service.get_order_history(order_id=order_id, actor=actor)


@router.patch(
    "/{order_id}/status",
    response_model=OrderDetailResponse,
    summary="Chuyển trạng thái đơn hàng theo đồ thị hợp lệ (STAFF/MANAGER/ADMIN)",
)
async def update_order_status(
    order_id: UUID,
    request: Request,
    payload: OrderStatusUpdateRequest,
    actor: Actor = Depends(require_order_staff_write),
    session: AsyncSession = Depends(get_db),
) -> OrderDetailResponse:
    """Cập nhật trạng thái đơn hàng và ghi nhật ký lịch sử."""
    service = OrderService(session)
    return await service.update_order_status(
        order_id=order_id,
        payload=payload,
        actor=actor,
        request_id=_extract_request_id(request),
    )


@router.post(
    "/{order_id}/cancel",
    response_model=OrderDetailResponse,
    summary="Hủy đơn hàng, giải phóng giữ hàng FEFO và ghi lý do vào lịch sử",
)
async def cancel_order(
    order_id: UUID,
    request: Request,
    payload: OrderCancelRequest,
    actor: Actor = Depends(require_order_read_or_create),
    session: AsyncSession = Depends(get_db),
) -> OrderDetailResponse:
    """Hủy đơn hàng và giải phóng reservation tại Inventory Service."""
    service = OrderService(session)
    return await service.cancel_order(
        order_id=order_id,
        payload=payload,
        actor=actor,
        request_id=_extract_request_id(request),
    )
