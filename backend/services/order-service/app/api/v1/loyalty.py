"""
Module: app.api.v1.loyalty (Order Service)
Nhiệm vụ: Mở các REST API endpoints cho chương trình Khách hàng thân thiết, VIP & Tri ân
          (`/api/v1/loyalty`):
          - `GET /loyalty/tiers`: Bảng chính sách hạng, ngưỡng chi tiêu, hệ số điểm & đặc quyền.
          - `POST /loyalty/jobs/birthday-vouchers`: Kích hoạt tác vụ quét sinh nhật & tặng voucher.
          - `POST /loyalty/jobs/evaluate-tiers`: Kích hoạt tác vụ xét lại hạng & bảo lưu 180 ngày.
          - `POST /loyalty/jobs/expire-points`: Kích hoạt tác vụ hết hạn điểm tích lũy quá hạn.
"""

from datetime import date
from typing import Optional

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import Actor, require_roles, verify_internal_key
from app.db.session import get_db
from app.schemas.loyalty import (
    BirthdayVoucherJobResponse,
    LoyaltyTiersConfigResponse,
    PointExpiryJobResponse,
    TierEvaluationJobResponse,
)
from app.services.loyalty_service import LoyaltyService

require_loyalty_admin_ops = require_roles("MANAGER", "ADMIN")

router = APIRouter(
    prefix="/loyalty",
    tags=["Loyalty & VIP Tiers"],
    dependencies=[Depends(verify_internal_key)],
)


@router.get(
    "/tiers",
    response_model=LoyaltyTiersConfigResponse,
    summary="Xem bảng quy chuẩn hạng thành viên, hệ số điểm và đặc quyền VIP",
)
async def get_loyalty_tiers(
    session: AsyncSession = Depends(get_db),
) -> LoyaltyTiersConfigResponse:
    """Trả về chính sách phân hạng STANDARD / SILVER / GOLD / VIP công khai."""
    service = LoyaltyService(session)
    return service.get_tiers_config()


@router.post(
    "/jobs/birthday-vouchers",
    response_model=BirthdayVoucherJobResponse,
    summary="Chạy tác vụ quét sinh nhật (trước 3–7 ngày) và tặng voucher tri ân tự động",
)
async def run_birthday_vouchers_job(
    target_date: Optional[date] = Query(
        default=None,
        description="Ngày tham chiếu (YYYY-MM-DD, mặc định hôm nay UTC) để quét sinh nhật.",
    ),
    actor: Actor = Depends(require_loyalty_admin_ops),
    session: AsyncSession = Depends(get_db),
) -> BirthdayVoucherJobResponse:
    """Phát hành voucher sinh nhật cá nhân (idempotent) cho thành viên sắp tới ngày sinh."""
    service = LoyaltyService(session)
    return await service.run_birthday_voucher_job(
        target_date=target_date,
        actor_id=actor.id,
    )


@router.post(
    "/jobs/evaluate-tiers",
    response_model=TierEvaluationJobResponse,
    summary="Chạy tác vụ xét lại hạng thành viên theo chi tiêu 12 tháng & bảo lưu hạng",
)
async def run_evaluate_tiers_job(
    _actor: Actor = Depends(require_loyalty_admin_ops),
    session: AsyncSession = Depends(get_db),
) -> TierEvaluationJobResponse:
    """Đánh giá lại toàn bộ thành viên thân thiết (nâng hạng, bảo lưu hoặc hạ hạng khi hết bảo lưu)."""
    service = LoyaltyService(session)
    return await service.run_tier_reevaluation_job()


@router.post(
    "/jobs/expire-points",
    response_model=PointExpiryJobResponse,
    summary="Chạy tác vụ hết hạn điểm tích lũy quá thời hạn lưu trữ theo FIFO",
)
async def run_expire_points_job(
    actor: Actor = Depends(require_loyalty_admin_ops),
    session: AsyncSession = Depends(get_db),
) -> PointExpiryJobResponse:
    """Hết hạn các lô điểm `EARN`/`BONUS` đã quá `expires_at` và ghi sổ cái `EXPIRE`."""
    service = LoyaltyService(session)
    return await service.run_point_expiry_job(actor_id=actor.id)
