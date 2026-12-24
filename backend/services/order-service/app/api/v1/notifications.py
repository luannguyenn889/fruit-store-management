"""
Module: app.api.v1.notifications (Order Service)
Nhiệm vụ: REST API quản lý thông báo in-app (chuông header) của người dùng hiện tại.
          Mọi truy vấn đều lọc nghiêm ngặt theo `user_id = actor.id`.
"""

from uuid import UUID

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import Actor, require_roles, verify_internal_key
from app.db.session import get_db
from app.schemas.notification import (
    MarkAllReadResponse,
    NotificationListResponse,
    NotificationResponse,
)
from app.services.notification_service import NotificationService

require_authenticated = require_roles("CUSTOMER", "STAFF", "MANAGER", "ADMIN")

router = APIRouter(
    prefix="/notifications",
    tags=["Notifications"],
    dependencies=[Depends(verify_internal_key)],
)


@router.get(
    "",
    response_model=NotificationListResponse,
    summary="Danh sách thông báo in-app của tài khoản hiện tại",
)
async def list_notifications(
    unread_only: bool = Query(default=False, description="Chỉ lấy thông báo chưa đọc"),
    page: int = Query(default=1, ge=1),
    limit: int = Query(default=20, ge=1, le=100),
    actor: Actor = Depends(require_authenticated),
    session: AsyncSession = Depends(get_db),
) -> NotificationListResponse:
    service = NotificationService(session)
    return await service.list_for_user(
        user_id=actor.id,
        unread_only=unread_only,
        page=page,
        limit=limit,
    )


@router.patch(
    "/{notification_id}/read",
    response_model=NotificationResponse,
    summary="Đánh dấu đã đọc một thông báo",
)
async def mark_notification_read(
    notification_id: UUID,
    actor: Actor = Depends(require_authenticated),
    session: AsyncSession = Depends(get_db),
) -> NotificationResponse:
    service = NotificationService(session)
    return await service.mark_read(
        notification_id=notification_id,
        user_id=actor.id,
    )


@router.post(
    "/read-all",
    response_model=MarkAllReadResponse,
    summary="Đánh dấu đã đọc toàn bộ thông báo của tài khoản hiện tại",
)
async def mark_all_notifications_read(
    actor: Actor = Depends(require_authenticated),
    session: AsyncSession = Depends(get_db),
) -> MarkAllReadResponse:
    service = NotificationService(session)
    return await service.mark_all_read(user_id=actor.id)
