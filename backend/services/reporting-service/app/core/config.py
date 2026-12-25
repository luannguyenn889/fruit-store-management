"""
Module: app.core.config (Reporting Service)
Nhiệm vụ: Quản lý cấu hình môi trường (.env) cho Reporting Service:
          - Cổng dịch vụ độc lập (`8006`).
          - Chuỗi kết nối `DATABASE_URL` tới `fruitstore_reporting_db` (role `reporting_user`, NFR-S08).
          - Khóa xác thực nội bộ `INTERNAL_API_KEY` từ API Gateway / các service nội bộ.
          - Địa chỉ REST của `catalog-service`, `inventory-service`, `order-service`, `payment-service`.
          - Tham số múi giờ `Asia/Ho_Chi_Minh` và chu kỳ Scheduler S9.
"""

from pydantic_settings import BaseSettings, SettingsConfigDict


class ReportingSettings(BaseSettings):
    """Lớp cấu hình trung tâm của Reporting Service."""

    ENVIRONMENT: str = "development"
    DEBUG: bool = True
    SERVICE_NAME: str = "FruitStore Reporting Service"
    API_V1_STR: str = "/api/v1"
    PORT: int = 8006

    # Chuỗi kết nối riêng biệt tới database của Reporting Service (NFR-S08)
    DATABASE_URL: str = (
        "postgresql+asyncpg://reporting_user:CHANGE_ME_reporting@localhost:5432/fruitstore_reporting_db"
    )

    # Khóa nội bộ kiểm tra request đến từ API Gateway hoặc giao tiếp nội bộ giữa các service
    INTERNAL_API_KEY: str = "fruitstore_internal_gateway_key_2026"

    # Địa chỉ các microservices nguồn để đồng bộ Read-Model qua HTTP REST (SOA, không JOIN chéo DB)
    CATALOG_SERVICE_URL: str = "http://localhost:8002"
    INVENTORY_SERVICE_URL: str = "http://localhost:8003"
    ORDER_SERVICE_URL: str = "http://localhost:8004"
    PAYMENT_SERVICE_URL: str = "http://localhost:8005"

    # Tham số báo cáo & tác vụ nền Scheduler S9
    TIMEZONE: str = "Asia/Ho_Chi_Minh"
    SCHEDULER_ENABLED: bool = True
    SCHEDULER_TTL_INTERVAL_SECONDS: int = 60
    SCHEDULER_SYNC_INTERVAL_SECONDS: int = 300
    EXPIRING_SOON_DAYS: int = 3

    # Tham số gợi ý nhập hàng & kích cầu (Task 7)
    RESTOCK_DEFAULT_LOOKBACK_DAYS: int = 14
    RESTOCK_DEFAULT_SAFETY_DAYS: int = 1
    RESTOCK_DEFAULT_LEAD_TIME_DAYS: int = 1
    RESTOCK_DEFAULT_CYCLE_DAYS: int = 2
    RESTOCK_FAST_WASTAGE_MAX: float = 0.05
    RESTOCK_SLOW_WASTAGE_MIN: float = 0.12
    RESTOCK_SPOIL_CAP_RATIO: float = 0.70
    AUTO_MARKDOWN_ENABLED: bool = False
    AUTO_MARKDOWN_INTERVAL_SECONDS: int = 3600

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=True,
        extra="ignore",
    )


settings = ReportingSettings()
