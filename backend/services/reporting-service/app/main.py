"""
Module: app.main (Reporting Service)
Nhiệm vụ: Điểm khởi chạy chính (Entrypoint) của Reporting Service tại cổng 8006:
          - Đăng ký bộ xử lý lỗi chuẩn `{code, message, details}`.
          - Middleware tiếp nhận, ghi log và phản hồi `X-Request-ID` (NFR-O01).
          - Cung cấp `/health` và `/api/v1/reports/health` kiểm tra kết nối DB thực tế
            (`SELECT 1`) tới `fruitstore_reporting_db` (FR-H02, NFR-O03).
          - Khởi chạy Scheduler S9 (FR-C13, FR-D09, FR-F06) trong `lifespan`.
          - Gắn router `sync` (`/api/v1/reports/sync*`) sau các endpoint `/health`.
"""

import asyncio
from contextlib import asynccontextmanager
import logging
from typing import AsyncIterator
from uuid import uuid4

from fastapi import Depends, FastAPI, Request, Response
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.reports import router as reports_router
from app.api.v1.sync import router as sync_router
from app.core.config import settings
from app.core.exceptions import AppError, register_exception_handlers
from app.db.session import AsyncSessionLocal, get_db
from app.services.restock_service import RestockService
from app.services.sync_service import SyncService
from app.core.deps import Actor
import httpx

logger = logging.getLogger("reporting-service")


async def _auto_markdown_loop() -> None:
    """Tùy chọn tự động áp/gỡ giảm giá theo hạn dùng (chỉ chạy khi AUTO_MARKDOWN_ENABLED=True)."""
    system_actor = Actor(
        id=uuid4(),
        role="ADMIN",
    )
    headers = {
        "X-Internal-Key": settings.INTERNAL_API_KEY,
        "X-User-Id": str(system_actor.id),
        "X-User-Role": "ADMIN",
    }
    while True:
        try:
            await asyncio.sleep(settings.AUTO_MARKDOWN_INTERVAL_SECONDS)
            async with AsyncSessionLocal() as session:
                res = await RestockService(session).get_suggestions(actor=system_actor)
            async with httpx.AsyncClient(timeout=5.0) as client:
                cat_base = f"{settings.CATALOG_SERVICE_URL.rstrip('/')}{settings.API_V1_STR}/catalog/products"
                for item in res.items:
                    md_action = next(
                        (a for a in item.actions if a.type == "EXPIRY_MARKDOWN"), None
                    )
                    if md_action is not None:
                        p = md_action.params
                        await client.post(
                            f"{cat_base}/{item.product_id}/sale",
                            json={
                                "discount_percent": str(p["discount_percent"]),
                                "starts_at": p["starts_at"],
                                "ends_at": p["ends_at"],
                                "sale_type": "EXPIRY_MARKDOWN",
                                "reason": p["reason"],
                            },
                            headers=headers,
                        )
                    elif item.is_on_sale and item.sale_type == "EXPIRY_MARKDOWN":
                        await client.delete(
                            f"{cat_base}/{item.product_id}/sale", headers=headers
                        )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("Lỗi auto-markdown loop: %s", exc)


async def _ttl_cleanup_loop() -> None:
    """Tác vụ nền Scheduler S9 dọn Reservation quá hạn (FR-C13) & Đơn quá hạn (FR-D09)."""
    while True:
        try:
            await asyncio.sleep(settings.SCHEDULER_TTL_INTERVAL_SECONDS)
            async with AsyncSessionLocal() as session:
                service = SyncService(session)
                await service.run_ttl_cleanup()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("Lỗi Scheduler S9 TTL cleanup: %s", exc)


async def _sync_read_model_loop() -> None:
    """Tác vụ nền Scheduler S9 đồng bộ Read-Model định kỳ (FR-F06)."""
    while True:
        try:
            await asyncio.sleep(settings.SCHEDULER_SYNC_INTERVAL_SECONDS)
            async with AsyncSessionLocal() as session:
                service = SyncService(session)
                await service.sync_all_read_models()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("Lỗi Scheduler S9 Read-Model sync: %s", exc)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:  # noqa: ARG001
    """
    Vòng đời khởi động/tắt của Reporting Service.
    Khởi chạy Scheduler S9 khi `SCHEDULER_ENABLED=True` và thu dọn sạch khi dừng.
    """
    logger.info(
        "Reporting Service starting up on port %s (scheduler_enabled=%s)",
        settings.PORT,
        settings.SCHEDULER_ENABLED,
    )
    tasks: list[asyncio.Task] = []
    if settings.SCHEDULER_ENABLED:
        tasks.append(asyncio.create_task(_ttl_cleanup_loop()))
        tasks.append(asyncio.create_task(_sync_read_model_loop()))
    if settings.AUTO_MARKDOWN_ENABLED:
        tasks.append(asyncio.create_task(_auto_markdown_loop()))
    try:
        yield
    finally:
        for task in tasks:
            task.cancel()
        for task in tasks:
            try:
                await task
            except asyncio.CancelledError:
                pass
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


app.include_router(sync_router, prefix=settings.API_V1_STR)
app.include_router(reports_router, prefix=settings.API_V1_STR)
