"""
Module: app.schemas.notification (Order Service)
Nhiệm vụ: Định nghĩa Pydantic v2 DTO cho API thông báo in-app (`notifications`).
"""

from datetime import datetime
from typing import Any, Dict, List, Optional
from uuid import UUID

from pydantic import BaseModel


class NotificationResponse(BaseModel):
    """Một thông báo in-app trả về cho chuông header."""

    id: UUID
    kind: str
    title: str
    message: str
    data: Optional[Dict[str, Any]] = None
    read: bool
    read_at: Optional[datetime] = None
    created_at: datetime


class NotificationListResponse(BaseModel):
    """Danh sách thông báo có phân trang và số lượng chưa đọc."""

    items: List[NotificationResponse]
    total: int
    unread_count: int
    page: int
    limit: int
    pages: int


class MarkAllReadResponse(BaseModel):
    """Kết quả đánh dấu đã đọc toàn bộ thông báo của người dùng."""

    updated_count: int
