"""
Module: app.core.config (Order Service)
Nhiệm vụ: Quản lý cấu hình môi trường (.env) cho Order Service:
          - Cổng dịch vụ độc lập (`8004`).
          - Chuỗi kết nối `DATABASE_URL` tới `fruitstore_order_db` (role `order_user`, NFR-S08).
          - Khóa xác thực nội bộ `INTERNAL_API_KEY` từ API Gateway / Payment Service.
          - Địa chỉ REST của `catalog-service`, `inventory-service`, `payment-service`.
"""

from pydantic_settings import BaseSettings, SettingsConfigDict


class OrderSettings(BaseSettings):
    """Lớp cấu hình trung tâm của Order Service."""

    ENVIRONMENT: str = "development"
    DEBUG: bool = True
    SERVICE_NAME: str = "FruitStore Order Service"
    API_V1_STR: str = "/api/v1"
    PORT: int = 8004

    # Chuỗi kết nối riêng biệt tới database của Order Service (NFR-S08)
    DATABASE_URL: str = (
        "postgresql+asyncpg://order_user:CHANGE_ME_order@localhost:5432/fruitstore_order_db"
    )

    # Khóa nội bộ kiểm tra request đến từ API Gateway hoặc giao tiếp nội bộ giữa các service
    INTERNAL_API_KEY: str = "fruitstore_internal_gateway_key_2026"

    # Địa chỉ các microservices liên kết qua HTTP REST (SOA, không JOIN chéo DB)
    CATALOG_SERVICE_URL: str = "http://localhost:8002"
    INVENTORY_SERVICE_URL: str = "http://localhost:8003"
    PAYMENT_SERVICE_URL: str = "http://localhost:8005"

    # Tham số nghiệp vụ mặc định theo SRS (BR-06, FR-D09)
    ORDER_PAYMENT_TTL_MINUTES: int = 15
    ORDER_PAYMENT_GRACE_MINUTES: int = 3
    ORDER_EXPIRE_BATCH: int = 50
    RESERVATION_SAFETY_BUFFER_MINUTES: int = 2
    MANAGER_ALERT_EMAILS: str = ""

    # Cấu hình Gmail SMTP gửi hóa đơn điện tử bất đồng bộ (Outbox Worker)
    SMTP_HOST: str = "smtp.gmail.com"
    SMTP_PORT: int = 587
    SMTP_USER: str = ""
    SMTP_PASSWORD: str = ""
    SMTP_FROM_NAME: str = "Fresh Orchard FruitStore"

    # Cấu hình Outbox Worker & luồng SSE thông báo thanh toán
    NOTIFY_WORKER_ENABLED: bool = True
    NOTIFY_POLL_SECONDS: int = 5
    NOTIFY_MAX_ATTEMPTS: int = 6
    ORDER_EVENTS_MAX_SECONDS: int = 1200
    ORDER_EVENTS_HEARTBEAT_SECONDS: int = 10

    # Tham số nghiệp vụ Khách hàng thân thiết, VIP & Tri ân
    LOYALTY_VND_PER_POINT: int = 10000
    LOYALTY_POINT_VALUE_VND: int = 1000
    LOYALTY_MAX_REDEEM_PERCENT: int = 50
    LOYALTY_POINT_TTL_DAYS: int = 365
    LOYALTY_TIER_WINDOW_DAYS: int = 365
    LOYALTY_TIER_RETENTION_DAYS: int = 180
    LOYALTY_SILVER_THRESHOLD: int = 3_000_000
    LOYALTY_GOLD_THRESHOLD: int = 10_000_000
    LOYALTY_VIP_THRESHOLD: int = 25_000_000
    BIRTHDAY_VOUCHER_MIN_DAYS_AHEAD: int = 3
    BIRTHDAY_VOUCHER_MAX_DAYS_AHEAD: int = 7
    BIRTHDAY_VOUCHER_VALID_AFTER_DAYS: int = 7
    ENABLE_DAILY_LOYALTY_JOB: bool = True

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=True,
        extra="ignore",
    )


settings = OrderSettings()
