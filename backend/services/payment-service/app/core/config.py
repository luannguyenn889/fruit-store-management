"""
Module: app.core.config (Payment Service)
Nhiệm vụ: Quản lý cấu hình môi trường (.env) cho Payment Service:
          - Cổng dịch vụ độc lập (`8005`).
          - Chuỗi kết nối `DATABASE_URL` tới `fruitstore_payment_db` (role `payment_user`, NFR-S08).
          - Khóa xác thực nội bộ `INTERNAL_API_KEY` từ API Gateway và giao tiếp nội bộ.
          - Địa chỉ REST của `order-service` và tham số sinh VietQR động.
"""

from pydantic_settings import BaseSettings, SettingsConfigDict


class PaymentSettings(BaseSettings):
    """Lớp cấu hình trung tâm của Payment Service."""

    ENVIRONMENT: str = "development"
    DEBUG: bool = True
    SERVICE_NAME: str = "FruitStore Payment Service"
    API_V1_STR: str = "/api/v1"
    PORT: int = 8005

    # Chuỗi kết nối riêng biệt tới database của Payment Service (NFR-S08)
    DATABASE_URL: str = (
        "postgresql+asyncpg://payment_user:CHANGE_ME_payment@localhost:5432/fruitstore_payment_db"
    )

    # Khóa nội bộ kiểm tra request đến từ API Gateway hoặc giao tiếp nội bộ
    INTERNAL_API_KEY: str = "fruitstore_internal_gateway_key_2026"

    # Địa chỉ Order Service qua HTTP REST (SOA, không JOIN chéo DB)
    ORDER_SERVICE_URL: str = "http://localhost:8004"

    # Cấu hình tài khoản nhận tiền cho VietQR động (BANK_QR)
    VIETQR_BANK_ID: str = "VCB"
    VIETQR_ACCOUNT_NO: str = "1029384756"

    # Secret Key xác thực HMAC-SHA256 cho Webhook SePay (whsec_...)
    SEPAY_WEBHOOK_SECRET: str = ""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=True,
        extra="ignore",
    )


settings = PaymentSettings()
