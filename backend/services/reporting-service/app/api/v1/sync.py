"""
Module: app.api.v1.sync (Reporting Service)
Nhiệm vụ: Cung cấp các endpoint kích hoạt và theo dõi đồng bộ Read-Model (TV2 - Sprint 3):
          - `POST /api/v1/reports/sync`: Kích hoạt đồng bộ thủ công (`ADMIN`, `MANAGER`).
          - `POST /api/v1/reports/internal/sync`: Đồng bộ nội bộ chỉ yêu cầu `X-Internal-Key`.
          - `GET /api/v1/reports/sync/status`: Xem trạng thái các `sync_checkpoints`.
"""

from typing import Optional

from fastapi import APIRouter, Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import Actor, require_roles, verify_internal_key
from app.db.session import get_db
from app.schemas.sync import SyncStatusResponse, SyncTriggerResponse
from app.services.sync_service import SourceServiceClient, SyncService

router = APIRouter(
    prefix="/reports",
    tags=["Reporting Sync"],
    dependencies=[Depends(verify_internal_key)],
)


def get_source_client() -> SourceServiceClient:
    """Dependency cung cấp `SourceServiceClient` (dễ dàng override khi kiểm thử)."""
    return SourceServiceClient()


def _get_request_id(request: Request) -> Optional[str]:
    return getattr(request.state, "request_id", None) or request.headers.get(
        "x-request-id"
    )


@router.post(
    "/sync",
    response_model=SyncTriggerResponse,
    summary="Kích hoạt đồng bộ Read-Model thủ công (ADMIN, MANAGER)",
)
async def trigger_manual_sync(
    request: Request,
    _actor: Actor = Depends(require_roles("MANAGER", "ADMIN")),
    session: AsyncSession = Depends(get_db),
    source_client: SourceServiceClient = Depends(get_source_client),
) -> SyncTriggerResponse:
    """Cho phép Admin/Manager chủ động chạy đồng bộ dữ liệu báo cáo ngay lập tức."""
    service = SyncService(session, source_client=source_client)
    return await service.sync_all_read_models(request_id=_get_request_id(request))


@router.post(
    "/internal/sync",
    response_model=SyncTriggerResponse,
    summary="Kích hoạt đồng bộ Read-Model nội bộ (chỉ X-Internal-Key)",
)
async def trigger_internal_sync(
    request: Request,
    session: AsyncSession = Depends(get_db),
    source_client: SourceServiceClient = Depends(get_source_client),
) -> SyncTriggerResponse:
    """Endpoint nội bộ phục vụ Scheduler/QA/Seed đồng bộ Read-Model không cần JWT user."""
    service = SyncService(session, source_client=source_client)
    return await service.sync_all_read_models(request_id=_get_request_id(request))


@router.get(
    "/sync/status",
    response_model=SyncStatusResponse,
    summary="Xem trạng thái điểm mốc đồng bộ Read-Model",
)
async def get_sync_status(
    _actor: Actor = Depends(require_roles("WAREHOUSE", "MANAGER", "ADMIN")),
    session: AsyncSession = Depends(get_db),
) -> SyncStatusResponse:
    """Trả về trạng thái đồng bộ gần nhất của các dịch vụ nguồn."""
    service = SyncService(session)
    return await service.get_sync_status()
