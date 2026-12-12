"""
Module: app.main (Reporting Service)
Nhiệm vụ: Điểm khởi chạy chính (Entrypoint) của Reporting Service tại cổng 8006:
          - Đăng ký bộ xử lý lỗi chuẩn `{code, message, details}`.
          - Middleware tiếp nhận, ghi log và phản hồi `X-Request-ID` (NFR-O01).
          - Cung cấp `/health` và `/api/v1/reports/health` kiểm tra kết nối DB thực tế
            (`SELECT 1`) tới `fruitstore_reporting_db` (FR-H02, NFR-O03).
          - Khung `lifespan` sẵn sàng cho TV2 gắn Scheduler S9 (đồng bộ Read-Model & TTL).
          - Sẵn sàng gắn router `reports` (TV2 & TV3) vào `/api/v1` sau các endpoint `/health`.
"""

from contextlib import asynccontextmanager
import logging
from typing import AsyncIterator
from uuid import uuid4

from fastapi import Depends, FastAPI, Request, Response
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.exceptions import AppError, register_exception_handlers
from app.db.session import get_db

logger = logging.getLogger("reporting-service")


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:  # noqa: ARG001
    """
    Vòng đời khởi động/tắt của Reporting Service.
    Khung chờ sẵn sàng để TV2 khởi chạy các tác vụ nền Scheduler S9 khi `SCHEDULER_ENABLED=True`
    và thu dọn sạch sẽ khi service dừng.
    """
    logger.info(
        "Reporting Service starting up on port %s (scheduler_enabled=%s)",
        settings.PORT,
        settings.SCHEDULER_ENABLED,
    )
    # Điểm móc Scheduler S9 của TV2 (ví dụ: khởi tạo background tasks TTL 60s & Sync 5m)
    try:
        yield
    finally:
        # Điểm dừng sạch Scheduler S9 của TV2 (cancel & await background tasks)
        logger.info("Reporting Service shutting down")


app = FastAPI(
    title=settings.SERVICE_NAME,
    version="1.0.0",
    description=(
        "Dịch vụ Báo cáo & Thống kê Read-Model (Reporting Service) thuộc kiến trúc SOA FruitStore. "
        "Sở hữu độc lập cơ sở dữ liệu `fruitstore_reporting_db`."
    ),
    docs_url="/docs",
    redoc_url="/redoc",
    lifespan=lifespan,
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
    """Thực thi `SELECT 1` xuống `fruitstore_reporting_db` để kiểm tra sức khỏe thực tế."""
    try:
        await session.execute(text("SELECT 1"))
    except Exception as exc:
        raise AppError(
            status_code=503,
            code="DB_UNAVAILABLE",
            message="Không thể kết nối tới cơ sở dữ liệu fruitstore_reporting_db.",
            details={"reason": str(exc)},
        ) from exc

    return {
        "status": "healthy",
        "service": "reporting-service",
        "database": "fruitstore_reporting_db",
    }


@app.get(
    "/health",
    tags=["Health Check"],
    summary="Kiểm tra trạng thái Reporting Service và kết nối DB",
)
async def health_check(session: AsyncSession = Depends(get_db)) -> dict:
    """Endpoint health check nội bộ tại `/health`."""
    return await _check_db_health(session)


@app.get(
    f"{settings.API_V1_STR}/reports/health",
    tags=["Health Check"],
    summary="Kiểm tra trạng thái Reporting Service thông qua API Gateway",
)
async def gateway_health_check(session: AsyncSession = Depends(get_db)) -> dict:
    """Endpoint health check định tuyến qua Gateway `/api/v1/reports/health`."""
    return await _check_db_health(session)


# Các router nghiệp vụ (`/api/v1/reports/*` của TV2/TV3) sẽ được gắn sau `/health` ở đây
# để đảm bảo không che mất route tĩnh `/api/v1/reports/health`.
