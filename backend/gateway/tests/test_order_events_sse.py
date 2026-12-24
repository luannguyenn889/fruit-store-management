"""
Module: tests.test_order_events_sse (API Gateway)
Nhiệm vụ: Kiểm thử proxy SSE `GET /api/v1/orders/{id}/events`, proxy `/api/v1/notifications`
          và rate-limit tạo đơn `POST /api/v1/orders` theo user (in-memory sliding window).
"""

from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import httpx
from httpx import ASGITransport, AsyncClient
import jwt
import pytest

from app import main as gw_main
from app.core.config import settings


def _make_token(sub: str, role: str = "CUSTOMER") -> str:
    return jwt.encode({"sub": sub, "role": role}, settings.SECRET_KEY, algorithm=settings.ALGORITHM)


@pytest.mark.asyncio
async def test_order_events_sse_requires_auth() -> None:
    oid = uuid4()
    async with AsyncClient(transport=ASGITransport(app=gw_main.app), base_url="http://test") as client:
        resp = await client.get(f"/api/v1/orders/{oid}/events")
        assert resp.status_code == 401


@pytest.mark.asyncio
async def test_order_events_sse_streams_and_propagates_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    oid = uuid4()
    token = _make_token(str(uuid4()))

    class FakeStreamResponse:
        status_code = 200
        headers = {"content-type": "text/event-stream"}

        async def aiter_bytes(self):
            yield b'event: snapshot\ndata: {"status":"PENDING_PAYMENT"}\n\n'
            yield b'event: order_paid\ndata: {"status":"PAID"}\n\n'

    class FakeStreamCtx:
        async def __aenter__(self) -> FakeStreamResponse:
            return FakeStreamResponse()

        async def __aexit__(self, *args: Any) -> None:
            return None

    class FakeClient:
        def __init__(self, timeout: Any = None) -> None:
            pass

        def stream(self, **kwargs: Any) -> FakeStreamCtx:
            return FakeStreamCtx()

        async def aclose(self) -> None:
            return None

    monkeypatch.setattr(gw_main.httpx, "AsyncClient", FakeClient)

    async with AsyncClient(transport=ASGITransport(app=gw_main.app), base_url="http://test") as client:
        resp = await client.get(
            f"/api/v1/orders/{oid}/events",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert resp.status_code == 200
        assert "event: order_paid" in resp.text

    # Upstream down -> 502
    class BrokenStreamCtx:
        async def __aenter__(self) -> Any:
            raise httpx.ConnectError("refused")

        async def __aexit__(self, *args: Any) -> None:
            return None

    class BrokenClient:
        def __init__(self, timeout: Any = None) -> None:
            pass

        def stream(self, **kwargs: Any) -> BrokenStreamCtx:
            return BrokenStreamCtx()

        async def aclose(self) -> None:
            return None

    monkeypatch.setattr(gw_main.httpx, "AsyncClient", BrokenClient)
    async with AsyncClient(transport=ASGITransport(app=gw_main.app), base_url="http://test") as client:
        resp = await client.get(
            f"/api/v1/orders/{oid}/events",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert resp.status_code == 502
        assert resp.json()["code"] == "UPSTREAM_UNAVAILABLE"


@pytest.mark.asyncio
async def test_order_create_rate_limit_isolated_per_user(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gw_main._ORDER_CREATE_BUCKETS.clear()
    monkeypatch.setattr(settings, "ORDER_CREATE_RATE_LIMIT_MAX", 2)
    monkeypatch.setattr(settings, "ORDER_CREATE_RATE_LIMIT_WINDOW_SECONDS", 60)

    class FakeOkClient:
        async def request(self, **kwargs: Any) -> SimpleNamespace:
            return SimpleNamespace(
                status_code=201,
                content=b'{"id":"ok"}',
                headers={"content-type": "application/json"},
            )

    gw_main.app.state.http_client = FakeOkClient()
    token_a = _make_token(str(uuid4()))
    token_b = _make_token(str(uuid4()))
    try:
        async with AsyncClient(transport=ASGITransport(app=gw_main.app), base_url="http://test") as client:
            r1 = await client.post("/api/v1/orders", headers={"Authorization": f"Bearer {token_a}"}, json={})
            r2 = await client.post("/api/v1/orders", headers={"Authorization": f"Bearer {token_a}"}, json={})
            r3 = await client.post("/api/v1/orders", headers={"Authorization": f"Bearer {token_a}"}, json={})
            assert r1.status_code == 201
            assert r2.status_code == 201
            assert r3.status_code == 429
            assert r3.json()["code"] == "RATE_LIMIT_EXCEEDED"
            assert "retry-after" in {k.lower() for k in r3.headers}

            # User B không bị ảnh hưởng bởi user A
            rb = await client.post("/api/v1/orders", headers={"Authorization": f"Bearer {token_b}"}, json={})
            assert rb.status_code == 201
    finally:
        gw_main.app.state.http_client = None
        gw_main._ORDER_CREATE_BUCKETS.clear()


@pytest.mark.asyncio
async def test_notifications_proxy_forwards_to_order_service() -> None:
    seen_urls: list[str] = []

    class FakeNotifyClient:
        async def request(self, **kwargs: Any) -> SimpleNamespace:
            seen_urls.append(str(kwargs.get("url")))
            return SimpleNamespace(
                status_code=200,
                content=b'{"items":[],"total":0,"unread_count":0,"page":1,"limit":20,"pages":1}',
                headers={"content-type": "application/json"},
            )

    gw_main.app.state.http_client = FakeNotifyClient()
    token = _make_token(str(uuid4()))
    try:
        async with AsyncClient(transport=ASGITransport(app=gw_main.app), base_url="http://test") as client:
            resp = await client.get(
                "/api/v1/notifications?limit=10",
                headers={"Authorization": f"Bearer {token}"},
            )
            assert resp.status_code == 200
            assert len(seen_urls) == 1
            assert seen_urls[0].startswith(settings.ORDER_SERVICE_URL.rstrip("/"))
            assert "/api/v1/notifications?limit=10" in seen_urls[0]
    finally:
        gw_main.app.state.http_client = None
