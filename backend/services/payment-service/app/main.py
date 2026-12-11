"""
Module: app.main (Payment Service)
Nhiệm vụ: Điểm khởi chạy chính (Entrypoint) của Payment Service tại cổng 8005:
          - Đăng ký bộ xử lý lỗi chuẩn `{code, message, details}`.
          - Middleware tiếp nhận, ghi log và phản hồi `X-Request-ID` (NFR-O01).
          - Cung cấp `/health` và `/api/v1/payments/health` kiểm tra kết nối DB thực tế
            (`SELECT 1`) tới `fruitstore_payment_db` (FR-H02, NFR-O03).
          - Gắn router `payments` vào `/api/v1`.
"""

import logging
from uuid import uuid4

from fastapi import Depends, FastAPI, Request, Response
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.payments import router as payments_router
from app.core.config import settings
from app.core.exceptions import AppError, register_exception_handlers
from app.db.session import get_db

logger = logging.getLogger("payment-service")

app = FastAPI(
    title=settings.SERVICE_NAME,
    version="1.0.0",
    description=(
        "Dịch vụ Thanh toán & Hoàn tiền (Payment Service) thuộc kiến trúc SOA FruitStore. "
        "Sở hữu độc lập cơ sở dữ liệu `fruitstore_payment_db`."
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


async def _check_db_health(session: AsyncSession) -> dict:
    """Thực thi `SELECT 1` xuống `fruitstore_payment_db` để kiểm tra sức khỏe thực tế."""
    try:
        await session.execute(text("SELECT 1"))
    except Exception as exc:
        raise AppError(
            status_code=503,
            code="DB_UNAVAILABLE",
            message="Không thể kết nối tới cơ sở dữ liệu fruitstore_payment_db.",
            details={"reason": str(exc)},
        ) from exc

    return {
        "status": "healthy",
        "service": "payment-service",
        "database": "fruitstore_payment_db",
    }


@app.get(
    "/health",
    tags=["Health Check"],
    summary="Kiểm tra trạng thái Payment Service và kết nối DB",
)
async def health_check(session: AsyncSession = Depends(get_db)) -> dict:
    """Endpoint health check nội bộ tại `/health`."""
    return await _check_db_health(session)


@app.get(
    f"{settings.API_V1_STR}/payments/health",
    tags=["Health Check"],
    summary="Kiểm tra trạng thái Payment Service qua API Gateway",
)
async def gateway_health_check(session: AsyncSession = Depends(get_db)) -> dict:
    """Endpoint health check công khai qua Gateway tại `/api/v1/payments/health`."""
    return await _check_db_health(session)


app.include_router(payments_router, prefix=settings.API_V1_STR)
