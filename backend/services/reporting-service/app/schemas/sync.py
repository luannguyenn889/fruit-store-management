"""
Module: app.schemas.sync (Reporting Service)
Nhiệm vụ: Định nghĩa Pydantic DTO cho trạng thái đồng bộ Read-Model và kích hoạt
          Scheduler S9 thủ công (`POST /reports/sync`, `POST /reports/internal/sync`,
          `GET /reports/sync/status`).
"""

from datetime import datetime
from typing import List, Optional

from pydantic import BaseModel, ConfigDict


class SyncCheckpointItem(BaseModel):
    """Thông tin điểm mốc đồng bộ của từng microservice nguồn."""

    model_config = ConfigDict(from_attributes=True)

    source_service: str
    last_synced_at: datetime
    status: str
    last_error: Optional[str] = None


class SyncTriggerResponse(BaseModel):
    """Kết quả trả về khi kích hoạt đồng bộ Read-Model thủ công."""

    status: str
    synced_at: datetime
    days_processed: int
    checkpoints: List[SyncCheckpointItem]


class SyncStatusResponse(BaseModel):
    """Danh sách trạng thái đồng bộ hiện tại của các dịch vụ nguồn."""

    checkpoints: List[SyncCheckpointItem]
