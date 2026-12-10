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

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=True,
        extra="ignore",
    )


settings = OrderSettings()
