"""Chính sách JWT và header dùng chung cho các route Gateway."""

from typing import Any, Dict, Optional, Tuple

import jwt
from fastapi import Request
from fastapi.responses import JSONResponse

from app.core.config import settings


# Danh sách các đường dẫn công khai trong Auth Service không yêu cầu Access Token JWT
PUBLIC_AUTH_PATHS = {
    "/api/v1/auth/login",
    "/api/v1/auth/google",
    "/api/v1/auth/register",
    "/api/v1/auth/refresh",
    "/api/v1/auth/forgot-password",
    "/api/v1/auth/reset-password",
}

# Các hop-by-hop headers không được chuyển tiếp qua proxy
HOP_BY_HOP_HEADERS = {
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailers",
    "transfer-encoding",
    "upgrade",
    "host",
    "content-length",
}


def is_public_route(method: str, path: str) -> bool:
    """
    Kiểm tra xem request hiện tại có thuộc nhóm công khai (không bắt buộc JWT) hay không:
    - `POST /api/v1/auth/login`, `/google`, `/register`
    - `GET /api/v1/catalog/**` (xem danh mục, sản phẩm, lịch sử giá công khai)
    - `GET /health`
    """
    normalized_path = path.rstrip("/") or "/"
    upper_method = method.upper()

    if upper_method == "OPTIONS":
        return True
    if normalized_path == "/health" and upper_method == "GET":
        return True
    if upper_method == "POST" and normalized_path in PUBLIC_AUTH_PATHS:
        return True
    if upper_method == "GET" and (
        normalized_path == "/api/v1/catalog"
        or normalized_path.startswith("/api/v1/catalog/")
    ):
        return True
    if upper_method == "GET" and normalized_path in {
        "/api/v1/inventory/health",
        "/api/v1/inventory/stock/public",
    }:
        return True
    if upper_method == "GET" and normalized_path in {
        "/api/v1/orders/health",
        "/api/v1/loyalty/tiers",
        "/api/v1/coupons/public",
    }:
        return True
    if upper_method == "GET" and normalized_path == "/api/v1/payments/health":
        return True
    if upper_method == "POST" and normalized_path in {
        "/api/v1/payments/callback",
        "/api/v1/payments/callback/sepay",
    }:
        return True
    if upper_method == "GET" and normalized_path == "/api/v1/reports/health":
        return True
    if upper_method == "GET" and normalized_path == "/api/v1/chatbot/health":
        return True
    if upper_method == "POST" and normalized_path in {
        "/api/v1/chatbot/chat",
        "/api/v1/chatbot/chat/stream",
    }:
        return True
    if (
        upper_method == "PATCH"
        and normalized_path.startswith("/api/v1/chatbot/messages/")
        and normalized_path.endswith("/feedback")
    ):
        return True
    return False


def verify_jwt_from_request(
    request: Request, require_token: bool
) -> Tuple[Optional[Dict[str, Any]], Optional[JSONResponse]]:
    """
    Trích xuất và xác thực Bearer JWT từ header `Authorization`.
    Trả về `(claims, None)` nếu hợp lệ, hoặc `(None, error_response)` nếu bắt buộc mà thiếu/sai.
    """
    auth_header = request.headers.get("authorization", "")
    if not auth_header or not auth_header.lower().startswith("bearer "):
        if require_token:
            return None, JSONResponse(
                status_code=401,
                content={
                    "code": "UNAUTHORIZED",
                    "message": "Yêu cầu xác thực. Vui lòng đăng nhập và gửi kèm Bearer Token.",
                    "details": {},
                },
            )
        return None, None

    token = auth_header.split(" ", 1)[1].strip()
    try:
        claims = jwt.decode(
            token,
            settings.SECRET_KEY,
            algorithms=[settings.ALGORITHM],
        )
        if not claims.get("sub") or not claims.get("role"):
            raise jwt.InvalidTokenError("Token thiếu thông tin định danh sub hoặc role.")
        return claims, None
    except jwt.ExpiredSignatureError:
        if require_token:
            return None, JSONResponse(
                status_code=401,
                content={
                    "code": "TOKEN_EXPIRED",
                    "message": "Phiên đăng nhập đã hết hạn. Vui lòng đăng nhập lại.",
                    "details": {},
                },
            )
        return None, None
    except jwt.PyJWTError:
        if require_token:
            return None, JSONResponse(
                status_code=401,
                content={
                    "code": "INVALID_TOKEN",
                    "message": "Token xác thực không hợp lệ.",
                    "details": {},
                },
            )
        return None, None


def build_upstream_headers(
    request: Request,
    request_id: str,
    claims: Optional[Dict[str, Any]],
) -> Dict[str, str]:
    """
    Xây dựng bộ headers sạch để chuyển tiếp xuống downstream service:
    - Xóa toàn bộ `X-User-*` và `X-Internal-Key` do client gửi (chống giả mạo quyền).
    - Gắn `X-Request-ID` và `X-Internal-Key` chuẩn của Gateway.
    - Gắn `X-User-Id` và `X-User-Role` từ JWT đã xác thực.
    """
    clean_headers: Dict[str, str] = {}
    for key, value in request.headers.items():
        lower_key = key.lower()
        if lower_key in HOP_BY_HOP_HEADERS:
            continue
        if lower_key.startswith("x-user-") or lower_key == "x-internal-key":
            continue
        clean_headers[key] = value

    clean_headers["X-Request-ID"] = request_id
    clean_headers["X-Internal-Key"] = settings.INTERNAL_API_KEY

    if claims:
        clean_headers["X-User-Id"] = str(claims["sub"])
        clean_headers["X-User-Role"] = str(claims["role"])

    return clean_headers


