"""
Module: app.main (Order Service)
Nhiệm vụ: Điểm khởi chạy chính (Entrypoint) của Order Service tại cổng 8004:
          - Đăng ký bộ xử lý lỗi chuẩn `{code, message, details}`.
          - Middleware tiếp nhận, ghi log và phản hồi `X-Request-ID` (NFR-O01).
          - Cung cấp `/health` và `/api/v1/orders/health` kiểm tra kết nối DB thực tế
            (`SELECT 1`) tới `fruitstore_order_db` (FR-H02, NFR-O03).
          - Sẵn sàng gắn router `customers` và `orders` (TV2) vào `/api/v1`.
"""

import logging
from uuid import uuid4

from fastapi import Depends, FastAPI, Request, Response
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.exceptions import AppError, register_exception_handlers
from app.db.session import get_db

logger = logging.getLogger("order-service")

app = FastAPI(
    title=settings.SERVICE_NAME,
    version="1.0.0",
    description=(
        "Dịch vụ Đơn hàng & Khách hàng (Order Service) thuộc kiến trúc SOA FruitStore. "
        "Sở hữu độc lập cơ sở dữ liệu `fruitstore_order_db`."
    ),
    docs_url="/docs",
    redoc_url="/redoc",
)

register_exception_handlers(app)


@app.middleware("http")
async def request_id_middleware(request: Request, call_next) -> Response:
    """Tiếp nhận hoặc khởi tạo `X-Request-ID` để truy vết log phân tán (NFR-O01)."""
    request_id = request.headers.get("x-request-id") or str(uuid4())
    request.state.request_id = request_id
    logger.info("[%s] %s %s", request_id, request.method, request.url.path)
    response: Response = await call_next(request)
    response.headers["X-Request-ID"] = request_id
    return response


# TODO (TV1/TV2): Sau khi TV2 hoàn thành `app/api/v1/customers.py` và `app/api/v1/orders.py`,
# gắn router tại đây với prefix=settings.API_V1_STR.


async def _check_db_health(session: AsyncSession) -> dict:
    """Thực thi `SELECT 1` xuống `fruitstore_order_db` để kiểm tra sức khỏe thực tế."""
    try:
        await session.execute(text("SELECT 1"))
    except Exception as exc:
        raise AppError(
            status_code=503,
            code="DB_UNAVAILABLE",
            message="Không thể kết nối tới cơ sở dữ liệu fruitstore_order_db.",
            details={"reason": str(exc)},
        ) from exc

    return {
        "status": "healthy",
        "service": "order-service",
        "database": "fruitstore_order_db",
    }


@app.get(
    "/health",
    tags=["Health Check"],
    summary="Kiểm tra trạng thái Order Service và kết nối DB",
)
async def health_check(session: AsyncSession = Depends(get_db)) -> dict:
    """Endpoint health check nội bộ tại `/health`."""
    return await _check_db_health(session)


@app.get(
    f"{settings.API_V1_STR}/orders/health",
    tags=["Health Check"],
    summary="Kiểm tra trạng thái Order Service thông qua API Gateway",
)
async def gateway_health_check(session: AsyncSession = Depends(get_db)) -> dict:
    """Endpoint health check định tuyến qua Gateway `/api/v1/orders/health`."""
    return await _check_db_health(session)
