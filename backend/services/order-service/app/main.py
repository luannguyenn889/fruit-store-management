"""
Module: app.main (Order Service)
Nhiệm vụ: Điểm khởi chạy chính (Entrypoint) của Order Service tại cổng 8004:
          - Đăng ký bộ xử lý lỗi chuẩn `{code, message, details}`.
          - Middleware tiếp nhận, ghi log và phản hồi `X-Request-ID` (NFR-O01).
          - Cung cấp `/health` và `/api/v1/orders/health` kiểm tra kết nối DB thực tế
            (`SELECT 1`) tới `fruitstore_order_db` (FR-H02, NFR-O03).
          - Sẵn sàng gắn router `customers` và `orders` (TV2) vào `/api/v1`.
"""

from contextlib import asynccontextmanager
import asyncio
import logging
from typing import AsyncIterator
from uuid import uuid4

from fastapi import Depends, FastAPI, Request, Response
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.exceptions import AppError, register_exception_handlers
from app.db.session import AsyncSessionLocal, get_db
from app.api.v1.coupons import router as coupons_router
from app.api.v1.customers import router as customers_router
from app.api.v1.loyalty import router as loyalty_router
from app.api.v1.notifications import router as notifications_router
from app.api.v1.orders import router as orders_router
from app.services.loyalty_service import LoyaltyService
from app.services.order_service import OrderService
from app.workers.notification_worker import process_pending_outbox_batch

logger = logging.getLogger("order-service")


async def _expire_overdue_orders_loop() -> None:
    """Tác vụ nền định kỳ 60 giây tự hủy đơn quá hạn TTL 15 phút và nhả giữ hàng FEFO."""
    while True:
        try:
            await asyncio.sleep(60)
            async with AsyncSessionLocal() as session:
                service = OrderService(session)
                result = await service.expire_overdue_orders()
                if result.expired_count > 0:
                    logger.info(
                        "Đã tự động hết hạn %d đơn hàng quá TTL thanh toán.",
                        result.expired_count,
                    )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("Lỗi khi chạy tác vụ nền dọn đơn quá hạn TTL: %s", exc)


async def _daily_loyalty_maintenance_loop() -> None:
    """
    Tác vụ nền định kỳ hằng ngày (kiểm tra mỗi 6 giờ, mọi thao tác đều idempotent):
    1. Quét sinh nhật thành viên thân thiết trước 3–7 ngày và cấp voucher sinh nhật.
    2. Đánh giá lại hạng thành viên hết bảo lưu theo tổng chi tiêu 12 tháng.
    3. Hết hạn các lô điểm quá thời hạn lưu trữ theo FIFO.
    """
    while True:
        try:
            await asyncio.sleep(30)
            if settings.ENABLE_DAILY_LOYALTY_JOB:
                async with AsyncSessionLocal() as session:
                    loyalty = LoyaltyService(session)
                    bday_res = await loyalty.run_birthday_voucher_job()
                    tier_res = await loyalty.run_tier_reevaluation_job()
                    exp_res = await loyalty.run_point_expiry_job()
                    if (
                        bday_res.granted_count > 0
                        or tier_res.upgraded_count > 0
                        or tier_res.downgraded_count > 0
                        or exp_res.expired_points_total > 0
                    ):
                        logger.info(
                            "Loyalty daily job: birthday=%d, tier_up=%d, tier_down=%d, expired_pts=%d",
                            bday_res.granted_count,
                            tier_res.upgraded_count,
                            tier_res.downgraded_count,
                            exp_res.expired_points_total,
                        )
            await asyncio.sleep(6 * 3600)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("Lỗi khi chạy tác vụ nền Loyalty định kỳ: %s", exc)
            await asyncio.sleep(3600)


async def _notification_outbox_loop() -> None:
    """Worker nền định kỳ xử lý hàng đợi `notification_outbox` (IN_APP & Gmail SMTP)."""
    poll_seconds = max(1, int(settings.NOTIFY_POLL_SECONDS))
    while True:
        try:
            await asyncio.sleep(poll_seconds)
            if not settings.NOTIFY_WORKER_ENABLED:
                continue
            async with AsyncSessionLocal() as session:
                stats = await process_pending_outbox_batch(session)
                if any(stats.values()):
                    logger.info("Notification outbox worker: %s", stats)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("Lỗi khi chạy notification outbox worker: %s", exc)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:  # noqa: ARG001
    """
    Vòng đời khởi động/tắt của Order Service.
    Khởi chạy background task định kỳ dọn đơn quá hạn TTL 15 phút, tác vụ tri ân/hạng hằng ngày
    và worker gửi thông báo bất đồng bộ từ `notification_outbox`.
    """
    logger.info("Order Service starting up on port %s", settings.PORT)
    expire_task = asyncio.create_task(_expire_overdue_orders_loop())
    loyalty_task = asyncio.create_task(_daily_loyalty_maintenance_loop())
    notify_task = asyncio.create_task(_notification_outbox_loop())
    try:
        yield
    finally:
        for task in (expire_task, loyalty_task, notify_task):
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        logger.info("Order Service shutting down")


app = FastAPI(
    title=settings.SERVICE_NAME,
    version="1.0.0",
    description=(
        "Dịch vụ Đơn hàng & Khách hàng (Order Service) thuộc kiến trúc SOA FruitStore. "
        "Sở hữu độc lập cơ sở dữ liệu `fruitstore_order_db`."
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


# Router nghiệp vụ sẽ được gắn sau các route /health ở cuối file để không che mất /api/v1/orders/health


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


app.include_router(customers_router, prefix=settings.API_V1_STR)
app.include_router(orders_router, prefix=settings.API_V1_STR)
app.include_router(coupons_router, prefix=settings.API_V1_STR)
app.include_router(loyalty_router, prefix=settings.API_V1_STR)
app.include_router(notifications_router, prefix=settings.API_V1_STR)
