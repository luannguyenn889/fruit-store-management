"""
Module: app.main (API Gateway)
Nhiệm vụ: Cổng giao tiếp tập trung (Reverse Proxy & JWT Authentication Gateway) chạy tại cổng 8000:
          1. Quản lý CORS tập trung cho Angular Frontend (`http://localhost:4200`).
          2. Sinh hoặc chuyển tiếp `X-Request-ID` để truy vết log xuyên suốt các service (NFR-O01).
          3. Loại bỏ hoàn toàn mọi header `X-User-*` và `X-Internal-Key` do client tự gửi (chống giả mạo quyền).
          4. Kiểm tra chữ ký & thời hạn JWT trên các route cần bảo vệ, trích xuất `sub` -> `X-User-Id`
             và `role` -> `X-User-Role` trước khi chuyển tiếp xuống `auth-service` (:8001) hoặc `catalog-service` (:8002).
          5. Trả mã lỗi chuẩn `502 UPSTREAM_UNAVAILABLE` nếu một microservice phía sau bị dừng,
             đảm bảo lỗi được cô lập từng phần (NFR-R03).
"""

from collections import defaultdict, deque
import time
from typing import Any, Deque, Dict, Optional, Tuple
from uuid import uuid4

import httpx
import jwt
from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse

from app.core.config import settings

app = FastAPI(
    title=settings.SERVICE_NAME,
    version="1.5.0",
    description=(
        "Cổng API Gateway trung tâm của hệ thống FruitStore SOA. "
        "Xác thực JWT, chống giả mạo header và định tuyến tới Auth (:8001), Catalog (:8002), "
        "Inventory (:8003), Order (:8004), Payment (:8005), Reporting (:8006) & Chatbot (:8007)."
    ),
    docs_url="/docs",
    redoc_url="/redoc",
)

# Cấu hình CORS tập trung tại Gateway (các service nội bộ không cần bật CORS)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["X-Request-ID"],
)

# Danh sách các đường dẫn công khai trong Auth Service không yêu cầu Access Token JWT
PUBLIC_AUTH_PATHS = {
    "/api/v1/auth/login",
    "/api/v1/auth/google",
    "/api/v1/auth/register",
    "/api/v1/auth/refresh",
    "/api/v1/auth/forgot-password",
    "/api/v1/auth/reset-password",
}

# Bộ đếm Rate Limit trượt 60 giây theo IP / User (NFR-S04)
RATE_LIMIT_WINDOW_SECONDS = 60
RATE_LIMIT_MAX_ATTEMPTS = 5
REGISTER_RATE_LIMIT_MAX = 10
CHATBOT_RATE_LIMIT_MAX = 15
_FAILED_LOGIN_BUCKETS: Dict[str, Deque[float]] = defaultdict(deque)
_FORGOT_PASSWORD_BUCKETS: Dict[str, Deque[float]] = defaultdict(deque)
_REGISTER_BUCKETS: Dict[str, Deque[float]] = defaultdict(deque)
_RESET_PASSWORD_BUCKETS: Dict[str, Deque[float]] = defaultdict(deque)
_CHATBOT_BUCKETS: Dict[str, Deque[float]] = defaultdict(deque)


def _extract_client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def _prune_bucket(bucket: Deque[float], now: float) -> None:
    cutoff = now - RATE_LIMIT_WINDOW_SECONDS
    while bucket and bucket[0] < cutoff:
        bucket.popleft()


def _is_rate_limited(
    buckets: Dict[str, Deque[float]],
    key: str,
    max_attempts: Optional[int] = None,
) -> bool:
    bucket = buckets.get(key)
    if not bucket:
        return False
    now = time.monotonic()
    _prune_bucket(bucket, now)
    if not bucket:
        buckets.pop(key, None)
        return False
    limit = RATE_LIMIT_MAX_ATTEMPTS if max_attempts is None else max_attempts
    return len(bucket) >= limit


def _record_rate_event(buckets: Dict[str, Deque[float]], key: str) -> None:
    now = time.monotonic()
    bucket = buckets[key]
    _prune_bucket(bucket, now)
    bucket.append(now)


def _rate_limit_response(message: str, request_id: str) -> JSONResponse:
    limited = JSONResponse(
        status_code=429,
        content={
            "code": "RATE_LIMIT_EXCEEDED",
            "message": message,
            "details": {"retry_after_seconds": RATE_LIMIT_WINDOW_SECONDS},
        },
    )
    limited.headers["X-Request-ID"] = request_id
    limited.headers["Retry-After"] = str(RATE_LIMIT_WINDOW_SECONDS)
    return limited


def _chatbot_rate_key(claims: Optional[Dict[str, Any]], client_ip: str) -> str:
    if claims and claims.get("sub"):
        return f"user:{claims['sub']}"
    return f"ip:{client_ip}"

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
    if upper_method == "GET" and normalized_path == "/api/v1/inventory/health":
        return True
    if upper_method == "GET" and normalized_path == "/api/v1/orders/health":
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


async def forward_request(
    request: Request,
    upstream_base_url: str,
    service_label: str,
    timeout: float = 15.0,
) -> Response:
    """Thực hiện kiểm tra JWT, làm sạch header và proxy request tới service đích."""
    request_id = request.headers.get("x-request-id") or str(uuid4())
    normalized_path = request.url.path.rstrip("/") or "/"
    upper_method = request.method.upper()

    # Chặn các route nội bộ service-to-service không cho client bên ngoài gọi qua Gateway
    if normalized_path.startswith(
        (
            "/api/v1/auth/internal",
            "/api/v1/orders/internal",
            "/api/v1/payments/internal",
            "/api/v1/reports/internal",
        )
    ):
        blocked = JSONResponse(
            status_code=403,
            content={
                "code": "FORBIDDEN_INTERNAL_ROUTE",
                "message": "Endpoint nội bộ không thể truy cập từ bên ngoài qua API Gateway.",
                "details": {},
            },
        )
        blocked.headers["X-Request-ID"] = request_id
        return blocked

    client_ip = _extract_client_ip(request)
    if upper_method == "POST" and normalized_path == "/api/v1/auth/login":
        if _is_rate_limited(_FAILED_LOGIN_BUCKETS, client_ip):
            return _rate_limit_response(
                "Bạn đã đăng nhập sai quá nhiều lần. Vui lòng thử lại sau 1 phút.",
                request_id,
            )

    if upper_method == "POST" and normalized_path == "/api/v1/auth/forgot-password":
        if _is_rate_limited(_FORGOT_PASSWORD_BUCKETS, client_ip):
            return _rate_limit_response(
                "Bạn đã gửi quá nhiều yêu cầu đặt lại mật khẩu. Vui lòng thử lại sau 1 phút.",
                request_id,
            )
        _record_rate_event(_FORGOT_PASSWORD_BUCKETS, client_ip)

    if upper_method == "POST" and normalized_path == "/api/v1/auth/register":
        if _is_rate_limited(_REGISTER_BUCKETS, client_ip, REGISTER_RATE_LIMIT_MAX):
            return _rate_limit_response(
                "Bạn đã gửi quá nhiều yêu cầu đăng ký tài khoản. Vui lòng thử lại sau 1 phút.",
                request_id,
            )
        _record_rate_event(_REGISTER_BUCKETS, client_ip)

    if upper_method == "POST" and normalized_path == "/api/v1/auth/reset-password":
        if _is_rate_limited(_RESET_PASSWORD_BUCKETS, client_ip):
            return _rate_limit_response(
                "Bạn đã thử đặt lại mật khẩu quá nhiều lần. Vui lòng thử lại sau 1 phút.",
                request_id,
            )
        _record_rate_event(_RESET_PASSWORD_BUCKETS, client_ip)

    require_token = not is_public_route(request.method, request.url.path)

    claims, auth_error = verify_jwt_from_request(request, require_token=require_token)
    if auth_error is not None:
        auth_error.headers["X-Request-ID"] = request_id
        return auth_error

    if upper_method == "POST" and normalized_path in {
        "/api/v1/chatbot/chat",
        "/api/v1/chatbot/chat/stream",
    }:
        chat_key = _chatbot_rate_key(claims, client_ip)
        if _is_rate_limited(_CHATBOT_BUCKETS, chat_key, CHATBOT_RATE_LIMIT_MAX):
            return _rate_limit_response(
                "Bạn đang gửi tin nhắn quá nhanh. Vui lòng chờ 1 phút rồi thử lại.",
                request_id,
            )
        _record_rate_event(_CHATBOT_BUCKETS, chat_key)

    upstream_headers = build_upstream_headers(request, request_id, claims)
    target_url = f"{upstream_base_url.rstrip('/')}{request.url.path}"
    if request.url.query:
        target_url = f"{target_url}?{request.url.query}"

    body = await request.body()

    try:
        client: Optional[httpx.AsyncClient] = getattr(
            request.app.state, "http_client", None
        )
        if client is not None:
            upstream_resp = await client.request(
                method=request.method,
                url=target_url,
                headers=upstream_headers,
                content=body,
                timeout=timeout,
            )
        else:
            async with httpx.AsyncClient(timeout=timeout) as temp_client:
                upstream_resp = await temp_client.request(
                    method=request.method,
                    url=target_url,
                    headers=upstream_headers,
                    content=body,
                )
    except httpx.RequestError as exc:
        err_resp = JSONResponse(
            status_code=502,
            content={
                "code": "UPSTREAM_UNAVAILABLE",
                "message": f"Dịch vụ '{service_label}' hiện không phản hồi. Vui lòng thử lại sau.",
                "details": {"service": service_label, "reason": str(exc)},
            },
        )
        err_resp.headers["X-Request-ID"] = request_id
        return err_resp

    response_headers = {
        k: v
        for k, v in upstream_resp.headers.items()
        if k.lower() not in HOP_BY_HOP_HEADERS and k.lower() != "x-request-id"
    }
    response_headers["X-Request-ID"] = request_id

    if (
        upper_method == "POST"
        and normalized_path == "/api/v1/auth/login"
        and upstream_resp.status_code in (401, 403)
    ):
        _record_rate_event(_FAILED_LOGIN_BUCKETS, client_ip)

    return Response(
        content=upstream_resp.content,
        status_code=upstream_resp.status_code,
        headers=response_headers,
        media_type=upstream_resp.headers.get("content-type"),
    )


@app.get("/health", tags=["Health Check"], summary="Kiểm tra trạng thái hoạt động của API Gateway")
async def gateway_health(request: Request) -> JSONResponse:
    """Kiểm tra trạng thái Gateway tại cổng 8000."""
    request_id = request.headers.get("x-request-id") or str(uuid4())
    resp = JSONResponse(
        status_code=200,
        content={
            "status": "healthy",
            "service": "api-gateway",
            "upstreams": {
                "auth_service": settings.AUTH_SERVICE_URL,
                "catalog_service": settings.CATALOG_SERVICE_URL,
                "inventory_service": settings.INVENTORY_SERVICE_URL,
                "order_service": settings.ORDER_SERVICE_URL,
                "payment_service": settings.PAYMENT_SERVICE_URL,
                "reporting_service": settings.REPORTING_SERVICE_URL,
                "chatbot_service": settings.CHATBOT_SERVICE_URL,
            },
        },
    )
    resp.headers["X-Request-ID"] = request_id
    return resp


@app.api_route(
    "/api/v1/auth/{path:path}",
    methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    tags=["Auth Proxy"],
    summary="Chuyển tiếp các yêu cầu xác thực sang Auth Service (:8001)",
)
async def proxy_auth(path: str, request: Request) -> Response:  # noqa: ARG001
    """Định tuyến mọi request `/api/v1/auth/*` sang `auth-service`."""
    return await forward_request(
        request=request,
        upstream_base_url=settings.AUTH_SERVICE_URL,
        service_label="auth-service",
    )


@app.api_route(
    "/api/v1/catalog/{path:path}",
    methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    tags=["Catalog Proxy"],
    summary="Chuyển tiếp các yêu cầu danh mục & sản phẩm sang Catalog Service (:8002)",
)
async def proxy_catalog(path: str, request: Request) -> Response:  # noqa: ARG001
    """Định tuyến mọi request `/api/v1/catalog/*` sang `catalog-service`."""
    return await forward_request(
        request=request,
        upstream_base_url=settings.CATALOG_SERVICE_URL,
        service_label="catalog-service",
    )


@app.api_route(
    "/api/v1/inventory/{path:path}",
    methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    tags=["Inventory Proxy"],
    summary="Chuyển tiếp các yêu cầu kho & lô FEFO sang Inventory Service (:8003)",
)
async def proxy_inventory(path: str, request: Request) -> Response:  # noqa: ARG001
    """Định tuyến mọi request `/api/v1/inventory/*` sang `inventory-service`."""
    return await forward_request(
        request=request,
        upstream_base_url=settings.INVENTORY_SERVICE_URL,
        service_label="inventory-service",
    )


@app.api_route(
    "/api/v1/orders",
    methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    tags=["Order Proxy"],
    summary="Chuyển tiếp yêu cầu danh sách/tạo đơn hàng sang Order Service (:8004)",
)
@app.api_route(
    "/api/v1/orders/{path:path}",
    methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    tags=["Order Proxy"],
    summary="Chuyển tiếp các yêu cầu đơn hàng sang Order Service (:8004)",
)
async def proxy_orders(request: Request, path: str = "") -> Response:  # noqa: ARG001
    """Định tuyến mọi request `/api/v1/orders` và `/api/v1/orders/*` sang `order-service`."""
    return await forward_request(
        request=request,
        upstream_base_url=settings.ORDER_SERVICE_URL,
        service_label="order-service",
    )


@app.api_route(
    "/api/v1/customers",
    methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    tags=["Customer Proxy"],
    summary="Chuyển tiếp yêu cầu danh sách/tạo khách hàng sang Order Service (:8004)",
)
@app.api_route(
    "/api/v1/customers/{path:path}",
    methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    tags=["Customer Proxy"],
    summary="Chuyển tiếp các yêu cầu khách hàng sang Order Service (:8004)",
)
async def proxy_customers(request: Request, path: str = "") -> Response:  # noqa: ARG001
    """Định tuyến mọi request `/api/v1/customers` và `/api/v1/customers/*` sang `order-service`."""
    return await forward_request(
        request=request,
        upstream_base_url=settings.ORDER_SERVICE_URL,
        service_label="order-service",
    )


@app.api_route(
    "/api/v1/payments",
    methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    tags=["Payment Proxy"],
    summary="Chuyển tiếp yêu cầu danh sách/tạo giao dịch thanh toán sang Payment Service (:8005)",
)
@app.api_route(
    "/api/v1/payments/{path:path}",
    methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    tags=["Payment Proxy"],
    summary="Chuyển tiếp các yêu cầu thanh toán & hoàn tiền sang Payment Service (:8005)",
)
async def proxy_payments(request: Request, path: str = "") -> Response:  # noqa: ARG001
    """Định tuyến mọi request `/api/v1/payments` và `/api/v1/payments/*` sang `payment-service`."""
    return await forward_request(
        request=request,
        upstream_base_url=settings.PAYMENT_SERVICE_URL,
        service_label="payment-service",
    )


@app.api_route(
    "/api/v1/reports",
    methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    tags=["Reporting Proxy"],
    summary="Chuyển tiếp yêu cầu báo cáo/dashboard sang Reporting Service (:8006)",
)
@app.api_route(
    "/api/v1/reports/{path:path}",
    methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    tags=["Reporting Proxy"],
    summary="Chuyển tiếp các yêu cầu báo cáo & đồng bộ sang Reporting Service (:8006)",
)
async def proxy_reports(request: Request, path: str = "") -> Response:  # noqa: ARG001
    """Định tuyến mọi request `/api/v1/reports` và `/api/v1/reports/*` sang `reporting-service`."""
    return await forward_request(
        request=request,
        upstream_base_url=settings.REPORTING_SERVICE_URL,
        service_label="reporting-service",
    )


async def forward_sse_stream(
    request: Request,
    upstream_base_url: str,
    service_label: str,
    timeout: float = 45.0,
) -> Response:
    """Chuyển tiếp SSE stream từ Chatbot Service về Client không buffer toàn bộ body, giữ nguyên mã lỗi 4xx/5xx."""
    request_id = request.headers.get("X-Request-ID") or str(uuid4())
    normalized_path = request.url.path.rstrip("/") or "/"
    client_ip = _extract_client_ip(request)

    claims, auth_error = verify_jwt_from_request(request, require_token=False)
    if auth_error is not None:
        auth_error.headers["X-Request-ID"] = request_id
        return auth_error

    chat_key = _chatbot_rate_key(claims, client_ip)
    if _is_rate_limited(_CHATBOT_BUCKETS, chat_key, CHATBOT_RATE_LIMIT_MAX):
        return _rate_limit_response(
            "Bạn đang gửi tin nhắn quá nhanh. Vui lòng chờ 1 phút rồi thử lại.",
            request_id,
        )
    _record_rate_event(_CHATBOT_BUCKETS, chat_key)

    upstream_headers = build_upstream_headers(request, request_id, claims)
    target_url = f"{upstream_base_url.rstrip('/')}{normalized_path}"
    if request.url.query:
        target_url = f"{target_url}?{request.url.query}"
    body = await request.body()

    stream_client = httpx.AsyncClient(timeout=timeout)
    upstream_ctx = stream_client.stream(
        method=request.method,
        url=target_url,
        headers=upstream_headers,
        content=body,
    )
    try:
        upstream_resp = await upstream_ctx.__aenter__()
    except httpx.RequestError as exc:
        await stream_client.aclose()
        err_resp = JSONResponse(
            status_code=502,
            content={
                "code": "UPSTREAM_UNAVAILABLE",
                "message": f"Dịch vụ '{service_label}' hiện không phản hồi. Vui lòng thử lại sau.",
                "details": {"service": service_label, "reason": str(exc)},
            },
        )
        err_resp.headers["X-Request-ID"] = request_id
        return err_resp
    except Exception:
        await stream_client.aclose()
        raise

    if upstream_resp.status_code != 200:
        try:
            raw_body = await upstream_resp.aread()
            response_headers = {
                k: v
                for k, v in upstream_resp.headers.items()
                if k.lower() not in HOP_BY_HOP_HEADERS and k.lower() != "x-request-id"
            }
            response_headers["X-Request-ID"] = request_id
            return Response(
                content=raw_body,
                status_code=upstream_resp.status_code,
                headers=response_headers,
                media_type=upstream_resp.headers.get("content-type"),
            )
        finally:
            await upstream_ctx.__aexit__(None, None, None)
            await stream_client.aclose()

    async def event_stream():
        try:
            async for chunk in upstream_resp.aiter_bytes():
                if chunk:
                    yield chunk
        except httpx.RequestError as exc:
            yield (
                f'event: error\ndata: {{"message": "Dịch vụ {service_label} gián đoạn: {exc}"}}\n\n'
            ).encode("utf-8")
        finally:
            await upstream_ctx.__aexit__(None, None, None)
            await stream_client.aclose()

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Request-ID": request_id,
        },
    )


@app.api_route(
    "/api/v1/chatbot/{path:path}",
    methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    tags=["Chatbot Proxy"],
    summary="Chuyển tiếp các yêu cầu Trợ lý AI sang Chatbot Service (:8007)",
)
async def proxy_chatbot(path: str, request: Request) -> Response:  # noqa: ARG001
    """Định tuyến mọi request `/api/v1/chatbot/*` sang `chatbot-service`."""
    if request.method.upper() == "POST" and path.rstrip("/") == "chat/stream":
        return await forward_sse_stream(
            request=request,
            upstream_base_url=settings.CHATBOT_SERVICE_URL,
            service_label="chatbot-service",
            timeout=45.0,
        )
    return await forward_request(
        request=request,
        upstream_base_url=settings.CHATBOT_SERVICE_URL,
        service_label="chatbot-service",
        timeout=30.0,
    )

