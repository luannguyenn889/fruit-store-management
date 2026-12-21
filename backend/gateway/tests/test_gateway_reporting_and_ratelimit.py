"""
Module: tests.test_gateway_reporting_and_ratelimit (API Gateway)
Nhiệm vụ: Kiểm thử định tuyến Proxy cho Reporting Service (`/api/v1/reports/*`),
          cô lập lỗi 502 khi Reporting tắt (AC-11), chặn route nội bộ `/reports/internal/*`
          và kiểm tra Rate Limit chuẩn NFR-S04 trên các endpoint Auth công khai.
"""

from types import SimpleNamespace
from typing import Any, Dict
from uuid import uuid4

import httpx
import jwt
import pytest
from httpx import ASGITransport, AsyncClient

from app import main as gw_main
from app.core.config import settings


def _make_token(sub: str, role: str = "MANAGER") -> str:
    """Tạo JWT Access Token hợp lệ để kiểm thử Gateway."""
    return jwt.encode(
        {"sub": sub, "role": role},
        settings.SECRET_KEY,
        algorithm=settings.ALGORITHM,
    )


def _clear_rate_buckets() -> None:
    """Xóa sạch toàn bộ bộ đếm Rate Limit trong bộ nhớ giữa các test case."""
    gw_main._FAILED_LOGIN_BUCKETS.clear()
    gw_main._FORGOT_PASSWORD_BUCKETS.clear()
    gw_main._REGISTER_BUCKETS.clear()
    gw_main._RESET_PASSWORD_BUCKETS.clear()
    gw_main.admission.buckets.clear()


@pytest.mark.asyncio
async def test_gateway_health_includes_reporting_service() -> None:
    """Kiểm tra `GET /health` của Gateway liệt kê đủ `reporting_service` (:8006)."""
    async with AsyncClient(
        transport=ASGITransport(app=gw_main.app), base_url="http://test"
    ) as client:
        resp = await client.get("/health")
        assert resp.status_code == 200
        data = resp.json()
        assert data["upstreams"]["reporting_service"] == settings.REPORTING_SERVICE_URL
        assert resp.headers.get("X-Request-ID")


@pytest.mark.asyncio
async def test_gateway_inventory_public_stock_is_public() -> None:
    """Kiểm tra `GET /api/v1/inventory/stock/public` công khai (BUG-01), còn route kho khác vẫn cần JWT."""
    captured: Dict[str, Any] = {}

    class FakeOkClient:
        async def request(self, **kwargs: Any) -> SimpleNamespace:
            captured.update(kwargs)
            return SimpleNamespace(
                status_code=200,
                content=b'{"products":[]}',
                headers={"content-type": "application/json"},
            )

    gw_main.app.state.http_client = FakeOkClient()
    try:
        async with AsyncClient(
            transport=ASGITransport(app=gw_main.app), base_url="http://test"
        ) as client:
            ok_resp = await client.get(
                "/api/v1/inventory/stock/public",
                headers={"X-Request-ID": "req-gw-inv-pub-01"},
            )
            assert ok_resp.status_code == 200
            assert ok_resp.headers.get("X-Request-ID") == "req-gw-inv-pub-01"
            assert (
                captured["url"]
                == f"{settings.INVENTORY_SERVICE_URL}/api/v1/inventory/stock/public"
            )
            assert captured["headers"]["X-Internal-Key"] == settings.INTERNAL_API_KEY

            private_resp = await client.get("/api/v1/inventory/stock/summary")
            assert private_resp.status_code == 401
            assert private_resp.json()["code"] == "UNAUTHORIZED"

            write_resp = await client.post("/api/v1/inventory/stock/public", json={})
            assert write_resp.status_code == 401
            assert write_resp.json()["code"] == "UNAUTHORIZED"
    finally:
        gw_main.app.state.http_client = None


@pytest.mark.asyncio
async def test_gateway_reporting_health_is_public_and_forwards_internal_key() -> None:
    """Kiểm tra `GET /api/v1/reports/health` công khai và gắn `X-Internal-Key` + `X-Request-ID`."""
    captured: Dict[str, Any] = {}

    class FakeOkClient:
        async def request(self, **kwargs: Any) -> SimpleNamespace:
            captured.update(kwargs)
            return SimpleNamespace(
                status_code=200,
                content=b'{"status":"healthy","service":"reporting-service"}',
                headers={"content-type": "application/json"},
            )

    gw_main.app.state.http_client = FakeOkClient()
    try:
        async with AsyncClient(
            transport=ASGITransport(app=gw_main.app), base_url="http://test"
        ) as client:
            resp = await client.get(
                "/api/v1/reports/health", headers={"X-Request-ID": "req-gw-rep-01"}
            )
            assert resp.status_code == 200
            assert resp.headers.get("X-Request-ID") == "req-gw-rep-01"
            assert captured["url"] == f"{settings.REPORTING_SERVICE_URL}/api/v1/reports/health"
            assert captured["headers"]["X-Internal-Key"] == settings.INTERNAL_API_KEY
            assert captured["headers"]["X-Request-ID"] == "req-gw-rep-01"
    finally:
        gw_main.app.state.http_client = None


@pytest.mark.asyncio
async def test_gateway_reporting_requires_jwt_and_strips_spoofed_headers() -> None:
    """Kiểm tra `/api/v1/reports/dashboard` bắt buộc JWT và lọc header giả mạo từ client."""
    captured: Dict[str, Any] = {}
    user_id = str(uuid4())
    token = _make_token(user_id, role="MANAGER")

    class FakeOkClient:
        async def request(self, **kwargs: Any) -> SimpleNamespace:
            captured.update(kwargs)
            return SimpleNamespace(
                status_code=200,
                content=b'{"has_data":false}',
                headers={"content-type": "application/json"},
            )

    gw_main.app.state.http_client = FakeOkClient()
    try:
        async with AsyncClient(
            transport=ASGITransport(app=gw_main.app), base_url="http://test"
        ) as client:
            unauth = await client.get("/api/v1/reports/dashboard")
            assert unauth.status_code == 401
            assert unauth.json()["code"] == "UNAUTHORIZED"

            authed = await client.get(
                "/api/v1/reports/dashboard?period=week",
                headers={
                    "Authorization": f"Bearer {token}",
                    "X-User-Role": "ADMIN",
                    "X-User-Id": "spoofed-id",
                    "X-Internal-Key": "spoofed-key",
                },
            )
            assert authed.status_code == 200
            assert (
                captured["url"]
                == f"{settings.REPORTING_SERVICE_URL}/api/v1/reports/dashboard?period=week"
            )
            assert captured["headers"]["X-User-Id"] == user_id
            assert captured["headers"]["X-User-Role"] == "MANAGER"
            assert captured["headers"]["X-Internal-Key"] == settings.INTERNAL_API_KEY
    finally:
        gw_main.app.state.http_client = None


@pytest.mark.asyncio
async def test_gateway_blocks_reporting_internal_route_and_handles_502() -> None:
    """Kiểm tra Gateway chặn `/api/v1/reports/internal/*` (403) và trả 502 khi Reporting tắt (AC-11)."""
    token = _make_token(str(uuid4()), role="ADMIN")

    class FakeBrokenClient:
        async def request(self, **kwargs: Any) -> SimpleNamespace:
            raise httpx.ConnectError("Connection refused")

    gw_main.app.state.http_client = FakeBrokenClient()
    try:
        async with AsyncClient(
            transport=ASGITransport(app=gw_main.app), base_url="http://test"
        ) as client:
            blocked = await client.post(
                "/api/v1/reports/internal/sync",
                headers={"Authorization": f"Bearer {token}"},
            )
            assert blocked.status_code == 403
            assert blocked.json()["code"] == "FORBIDDEN_INTERNAL_ROUTE"

            down = await client.get(
                "/api/v1/reports/dashboard",
                headers={"Authorization": f"Bearer {token}"},
            )
            assert down.status_code == 502
            assert down.json()["code"] == "UPSTREAM_UNAVAILABLE"
            assert down.json()["details"]["service"] == "reporting-service"
    finally:
        gw_main.app.state.http_client = None


@pytest.mark.asyncio
async def test_gateway_rate_limit_for_auth_public_endpoints(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Kiểm tra Rate Limit (NFR-S04) cho `login` sai, `forgot-password`, `register`, `reset-password`."""
    _clear_rate_buckets()
    monkeypatch.setattr(gw_main, "RATE_LIMIT_MAX_ATTEMPTS", 2)
    monkeypatch.setattr(gw_main, "REGISTER_RATE_LIMIT_MAX", 2)

    class FakeAuthClient:
        async def request(self, **kwargs: Any) -> SimpleNamespace:
            if str(kwargs.get("url", "")).endswith("/login"):
                return SimpleNamespace(
                    status_code=401,
                    content=b'{"code":"INVALID_CREDENTIALS","message":"Sai mat khau"}',
                    headers={"content-type": "application/json"},
                )
            return SimpleNamespace(
                status_code=200,
                content=b'{"ok":true}',
                headers={"content-type": "application/json"},
            )

    gw_main.app.state.http_client = FakeAuthClient()
    try:
        async with AsyncClient(
            transport=ASGITransport(app=gw_main.app), base_url="http://test"
        ) as client:
            # 1. Đăng nhập sai quá ngưỡng -> 429
            for _ in range(2):
                r = await client.post("/api/v1/auth/login", json={"email": "a@b.c", "password": "x"})
                assert r.status_code == 401
            r_limited = await client.post("/api/v1/auth/login", json={"email": "a@b.c", "password": "x"})
            assert r_limited.status_code == 429
            assert r_limited.json()["code"] == "RATE_LIMIT_EXCEEDED"
            assert r_limited.headers.get("Retry-After") == str(gw_main.RATE_LIMIT_WINDOW_SECONDS)

            # 2. Quên mật khẩu, đăng ký, đặt lại mật khẩu vượt ngưỡng -> 429
            for endpoint in (
                "/api/v1/auth/forgot-password",
                "/api/v1/auth/register",
                "/api/v1/auth/reset-password",
            ):
                for _ in range(2):
                    ok_resp = await client.post(endpoint, json={})
                    assert ok_resp.status_code == 200
                limited_resp = await client.post(endpoint, json={})
                assert limited_resp.status_code == 429
                assert limited_resp.json()["code"] == "RATE_LIMIT_EXCEEDED"
                assert limited_resp.headers.get("Retry-After")
    finally:
        gw_main.app.state.http_client = None
        _clear_rate_buckets()
