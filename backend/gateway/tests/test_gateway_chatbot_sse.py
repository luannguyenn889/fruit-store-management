"""
Module: tests.test_gateway_chatbot_sse (API Gateway)
Nhiệm vụ: Kiểm thử truyền nguyên mã lỗi 4xx/5xx và 502 từ forward_sse_stream,
          cô lập rate-limit theo user_id vs IP và trả header Retry-After khi 429.
"""

from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import httpx
import jwt
import pytest
from httpx import ASGITransport, AsyncClient

from app import main as gw_main
from app.core.config import settings


def _make_token(sub: str, role: str = "CUSTOMER") -> str:
    return jwt.encode({"sub": sub, "role": role}, settings.SECRET_KEY, algorithm=settings.ALGORITHM)


@pytest.mark.asyncio
async def test_gateway_sse_propagates_upstream_error_status(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gw_main._CHATBOT_BUCKETS.clear()

    class FakeStreamResponse:
        status_code = 422
        headers = {"content-type": "application/json"}

        async def aread(self) -> bytes:
            return b'{"code":"INVALID_IMAGE_MIME","message":"Only JPG/PNG/WEBP"}'

    class FakeStreamCtx:
        async def __aenter__(self) -> FakeStreamResponse:
            return FakeStreamResponse()

        async def __aexit__(self, *args: Any) -> None:
            return None

    class FakeAsyncClient:
        def __init__(self, timeout: float = 45.0) -> None:
            pass

        def stream(self, **kwargs: Any) -> FakeStreamCtx:
            return FakeStreamCtx()

        async def aclose(self) -> None:
            return None

    monkeypatch.setattr(gw_main.httpx, "AsyncClient", FakeAsyncClient)

    async with AsyncClient(transport=ASGITransport(app=gw_main.app), base_url="http://test") as client:
        resp = await client.post(
            "/api/v1/chatbot/chat/stream",
            json={"message": "test"},
        )
        assert resp.status_code == 422
        assert resp.json()["code"] == "INVALID_IMAGE_MIME"


@pytest.mark.asyncio
async def test_gateway_sse_returns_502_when_upstream_down(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gw_main._CHATBOT_BUCKETS.clear()

    class BrokenStreamCtx:
        async def __aenter__(self) -> Any:
            raise httpx.ConnectError("Connection refused")

        async def __aexit__(self, *args: Any) -> None:
            return None

    class FakeBrokenClient:
        def __init__(self, timeout: float = 45.0) -> None:
            pass

        def stream(self, **kwargs: Any) -> BrokenStreamCtx:
            return BrokenStreamCtx()

        async def aclose(self) -> None:
            return None

    monkeypatch.setattr(gw_main.httpx, "AsyncClient", FakeBrokenClient)

    async with AsyncClient(transport=ASGITransport(app=gw_main.app), base_url="http://test") as client:
        resp = await client.post(
            "/api/v1/chatbot/chat/stream",
            json={"message": "test"},
        )
        assert resp.status_code == 502
        assert resp.json()["code"] == "UPSTREAM_UNAVAILABLE"


@pytest.mark.asyncio
async def test_gateway_chatbot_rate_limit_isolates_users_and_sets_retry_after(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gw_main._CHATBOT_BUCKETS.clear()
    monkeypatch.setattr(gw_main, "CHATBOT_RATE_LIMIT_MAX", 2)

    class FakeOkClient:
        async def request(self, **kwargs: Any) -> SimpleNamespace:
            return SimpleNamespace(
                status_code=200,
                content=b'{"reply":"ok"}',
                headers={"content-type": "application/json"},
            )

    gw_main.app.state.http_client = FakeOkClient()
    token_a = _make_token(str(uuid4()))
    token_b = _make_token(str(uuid4()))

    try:
        async with AsyncClient(transport=ASGITransport(app=gw_main.app), base_url="http://test") as client:
            for _ in range(2):
                ok_a = await client.post(
                    "/api/v1/chatbot/chat",
                    headers={"Authorization": f"Bearer {token_a}"},
                    json={"message": "hi"},
                )
                assert ok_a.status_code == 200

            # User A bị giới hạn 429 kèm Retry-After
            limited_a = await client.post(
                "/api/v1/chatbot/chat",
                headers={"Authorization": f"Bearer {token_a}"},
                json={"message": "hi again"},
            )
            assert limited_a.status_code == 429
            assert limited_a.headers.get("Retry-After") == str(gw_main.RATE_LIMIT_WINDOW_SECONDS)

            # User B cùng IP vẫn gọi bình thường
            ok_b = await client.post(
                "/api/v1/chatbot/chat",
                headers={"Authorization": f"Bearer {token_b}"},
                json={"message": "hi from B"},
            )
            assert ok_b.status_code == 200
    finally:
        gw_main.app.state.http_client = None
        gw_main._CHATBOT_BUCKETS.clear()
