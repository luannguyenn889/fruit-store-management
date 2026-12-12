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

from datetime import date
from typing import List, Optional
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import Actor, require_roles, verify_internal_key
from app.db.session import get_db
from app.schemas.order import (
    ExpireOverdueOrdersResponse,
    InternalMarkFailedRequest,
    InternalMarkPaidRequest,
    InternalMarkRefundedRequest,
    OrderCancelRequest,
    OrderCreateRequest,
    OrderDetailResponse,
    OrderListResponse,
    OrderStatusHistoryResponse,
    OrderStatusUpdateRequest,
)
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
