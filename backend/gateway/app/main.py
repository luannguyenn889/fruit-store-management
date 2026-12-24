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
import asyncio
from contextlib import asynccontextmanager
import time
from typing import Any, Deque, Dict, Optional
from uuid import uuid4

import httpx
from anyio import CancelScope
from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.chat_admission import AdmissionDecision, WINDOW_SECONDS as CHAT_RATE_WINDOW, admission, chat_error, read_chat_body
from app.chatbot_proxy import ChatbotProxyStreamResponse, forward_chat_stream
from app.core.config import settings
from app.order_events_proxy import forward_order_events_stream
from app.request_policy import HOP_BY_HOP_HEADERS, build_upstream_headers, is_public_route, verify_jwt_from_request


@asynccontextmanager
async def lifespan(_app: FastAPI):
    await admission.start()
    try:
        yield
    finally:
        await admission.close()

app = FastAPI(
    title=settings.SERVICE_NAME,
    version="1.5.0",
    lifespan=lifespan,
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

# Bộ đếm Rate Limit trượt 60 giây theo IP / User (NFR-S04)
RATE_LIMIT_WINDOW_SECONDS = 60
RATE_LIMIT_MAX_ATTEMPTS = 5
REGISTER_RATE_LIMIT_MAX = 10
_FAILED_LOGIN_BUCKETS: Dict[str, Deque[float]] = defaultdict(deque)
_FORGOT_PASSWORD_BUCKETS: Dict[str, Deque[float]] = defaultdict(deque)
_REGISTER_BUCKETS: Dict[str, Deque[float]] = defaultdict(deque)
_RESET_PASSWORD_BUCKETS: Dict[str, Deque[float]] = defaultdict(deque)
_ORDER_CREATE_BUCKETS: Dict[str, Deque[float]] = defaultdict(deque)


def _prune_bucket_window(bucket: Deque[float], now: float, window_seconds: int) -> None:
    cutoff = now - window_seconds
    while bucket and bucket[0] < cutoff:
        bucket.popleft()


def _is_order_create_rate_limited(key: str) -> bool:
    bucket = _ORDER_CREATE_BUCKETS.get(key)
    if not bucket:
        return False
    now = time.monotonic()
    _prune_bucket_window(bucket, now, settings.ORDER_CREATE_RATE_LIMIT_WINDOW_SECONDS)
    if not bucket:
        _ORDER_CREATE_BUCKETS.pop(key, None)
        return False
    return len(bucket) >= settings.ORDER_CREATE_RATE_LIMIT_MAX


def _record_order_create_event(key: str) -> None:
    now = time.monotonic()
    bucket = _ORDER_CREATE_BUCKETS[key]
    _prune_bucket_window(bucket, now, settings.ORDER_CREATE_RATE_LIMIT_WINDOW_SECONDS)
    bucket.append(now)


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
            "/api/v1/coupons/internal",
            "/api/v1/loyalty/internal",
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

    # Rate-limit tạo đơn hàng theo user (fallback IP) để chống spam giữ kho
    if upper_method == "POST" and normalized_path == "/api/v1/orders":
        order_rate_key = _chatbot_rate_key(claims, client_ip)
        if _is_order_create_rate_limited(order_rate_key):
            limited = JSONResponse(
                status_code=429,
                content={
                    "code": "RATE_LIMIT_EXCEEDED",
                    "message": "Bạn đang tạo đơn hàng quá nhanh. Vui lòng thử lại sau ít phút.",
                    "details": {
                        "retry_after_seconds": settings.ORDER_CREATE_RATE_LIMIT_WINDOW_SECONDS
                    },
                },
            )
            limited.headers["X-Request-ID"] = request_id
            limited.headers["Retry-After"] = str(
                settings.ORDER_CREATE_RATE_LIMIT_WINDOW_SECONDS
            )
            return limited
        _record_order_create_event(order_rate_key)

    upstream_headers = build_upstream_headers(request, request_id, claims)
    response = await _send_upstream_request(
        request, upstream_base_url, service_label, timeout, request_id, upstream_headers, await request.body()
    )
    if (
        upper_method == "POST"
        and normalized_path == "/api/v1/auth/login"
        and response.status_code in (401, 403)
    ):
        _record_rate_event(_FAILED_LOGIN_BUCKETS, client_ip)
    return response


async def _send_upstream_request(
    request: Request, upstream_base_url: str, service_label: str, timeout: float,
    request_id: str, upstream_headers: Dict[str, str], body: bytes,
) -> Response:
    target_url = f"{upstream_base_url.rstrip('/')}{request.url.path}"
    if request.url.query:
        target_url = f"{target_url}?{request.url.query}"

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
async def proxy_orders(request: Request, path: str = "") -> Response:
    """Định tuyến mọi request `/api/v1/orders` và `/api/v1/orders/*` sang `order-service`."""
    if request.method.upper() == "GET" and path.rstrip("/").endswith("/events"):
        request_id = request.headers.get("x-request-id") or str(uuid4())
        claims, auth_error = verify_jwt_from_request(request, require_token=True)
        if auth_error is not None:
            auth_error.headers["X-Request-ID"] = request_id
            return auth_error
        headers = build_upstream_headers(request, request_id, claims)
        return await forward_order_events_stream(
            request=request,
            upstream_base_url=settings.ORDER_SERVICE_URL,
            request_id=request_id,
            headers=headers,
            hop_headers=HOP_BY_HOP_HEADERS,
            http_client_factory=httpx.AsyncClient,
        )
    return await forward_request(
        request=request,
        upstream_base_url=settings.ORDER_SERVICE_URL,
        service_label="order-service",
    )


@app.api_route(
    "/api/v1/notifications",
    methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    tags=["Notification Proxy"],
    summary="Chuyển tiếp yêu cầu thông báo in-app sang Order Service (:8004)",
)
@app.api_route(
    "/api/v1/notifications/{path:path}",
    methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    tags=["Notification Proxy"],
    summary="Chuyển tiếp các yêu cầu thông báo in-app sang Order Service (:8004)",
)
async def proxy_notifications(request: Request, path: str = "") -> Response:  # noqa: ARG001
    """Định tuyến mọi request `/api/v1/notifications` và `/api/v1/notifications/*` sang `order-service`."""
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
    "/api/v1/coupons",
    methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    tags=["Coupon Proxy"],
    summary="Chuyển tiếp yêu cầu mã khuyến mãi sang Order Service (:8004)",
)
@app.api_route(
    "/api/v1/coupons/{path:path}",
    methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    tags=["Coupon Proxy"],
    summary="Chuyển tiếp các yêu cầu mã khuyến mãi sang Order Service (:8004)",
)
async def proxy_coupons(request: Request, path: str = "") -> Response:  # noqa: ARG001
    """Định tuyến mọi request `/api/v1/coupons` và `/api/v1/coupons/*` sang `order-service`."""
    return await forward_request(
        request=request,
        upstream_base_url=settings.ORDER_SERVICE_URL,
        service_label="order-service",
    )


@app.api_route(
    "/api/v1/loyalty",
    methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    tags=["Loyalty Proxy"],
    summary="Chuyển tiếp yêu cầu chương trình khách hàng thân thiết sang Order Service (:8004)",
)
@app.api_route(
    "/api/v1/loyalty/{path:path}",
    methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    tags=["Loyalty Proxy"],
    summary="Chuyển tiếp các yêu cầu khách hàng thân thiết sang Order Service (:8004)",
)
async def proxy_loyalty(request: Request, path: str = "") -> Response:  # noqa: ARG001
    """Định tuyến mọi request `/api/v1/loyalty` và `/api/v1/loyalty/*` sang `order-service`."""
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


@app.api_route(
    "/api/v1/chatbot/{path:path}",
    methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    tags=["Chatbot Proxy"],
    summary="Chuyển tiếp các yêu cầu Trợ lý AI sang Chatbot Service (:8007)",
)
async def proxy_chatbot(path: str, request: Request) -> Response:  # noqa: ARG001
    """Định tuyến mọi request `/api/v1/chatbot/*` sang `chatbot-service`."""
    chat_path = path.rstrip("/")
    if request.method != "POST" or chat_path not in {"chat", "chat/stream"}:
        return await forward_request(request, settings.CHATBOT_SERVICE_URL, "chatbot-service", timeout=30.0)

    request_id = request.headers.get("X-Request-ID") or str(uuid4())
    claims, auth_error = verify_jwt_from_request(request, require_token=False)
    if auth_error is not None:
        auth_error.headers["X-Request-ID"] = request_id
        return auth_error

    deadline = asyncio.get_running_loop().time() + settings.CHATBOT_PROXY_TIMEOUT_SECONDS
    try:
        async with asyncio.timeout_at(deadline):
            lease, decision = await admission.acquire(_chatbot_rate_key(claims, _extract_client_ip(request)))
    except TimeoutError:
        return chat_error(504, "CHAT_TIMEOUT", "Lượt chat đã hết thời gian xử lý.", request_id)
    if decision == AdmissionDecision.RATE_LIMITED:
        return chat_error(429, "RATE_LIMIT_EXCEEDED", "Bạn đang gửi tin nhắn quá nhanh.", request_id, CHAT_RATE_WINDOW)
    if decision == AdmissionDecision.BUSY:
        return chat_error(429, "CHATBOT_BUSY", "Trợ lý đang xử lý nhiều lượt chat. Vui lòng thử lại sau.", request_id, 2)
    if lease is None:
        return chat_error(503, "CHAT_ADMISSION_UNAVAILABLE", "Chưa thể tiếp nhận lượt chat. Vui lòng thử lại sau.", request_id, 2)

    response = None
    try:
        async with asyncio.timeout_at(deadline):
            body = await read_chat_body(request, request_id)
            if isinstance(body, Response):
                return body
            headers = build_upstream_headers(request, request_id, claims)
            if chat_path == "chat/stream":
                response = await forward_chat_stream(
                    request, settings.CHATBOT_SERVICE_URL, request_id, headers, body,
                    HOP_BY_HOP_HEADERS, deadline, lease,
                )
                return response
            return await _send_upstream_request(
                request, settings.CHATBOT_SERVICE_URL, "chatbot-service",
                settings.CHATBOT_PROXY_TIMEOUT_SECONDS, request_id, headers, body,
            )
    except TimeoutError:
        return chat_error(504, "CHAT_TIMEOUT", "Lượt chat đã hết thời gian xử lý.", request_id)
    finally:
        if not isinstance(response, ChatbotProxyStreamResponse):
            with CancelScope(shield=True):
                await admission.release(lease)
