"""
Module: tests.test_gateway_chatbot_sse (API Gateway)
Nhiệm vụ: Kiểm thử truyền nguyên mã lỗi 4xx/5xx và 502 từ forward_sse_stream,
          cô lập rate-limit theo user_id vs IP và trả header Retry-After khi 429.
"""

import asyncio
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
    gw_main.admission.buckets.clear()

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
    gw_main.admission.buckets.clear()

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
    gw_main.admission.buckets.clear()
    monkeypatch.setattr(settings, "CHATBOT_RATE_LIMIT_MAX", 2)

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
        gw_main.admission.buckets.clear()


@pytest.mark.asyncio
@pytest.mark.parametrize("endpoint", ["chat", "chat/stream"])
async def test_chat_body_limit_applies_before_proxying(endpoint: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "CHATBOT_MAX_BODY_BYTES", 16)

    async def body():
        yield b"1234567890"
        yield b"abcdefghij"
        raise AssertionError("Gateway should stop reading after exceeding the limit")

    gw_main.admission.buckets.clear()
    async with AsyncClient(transport=ASGITransport(app=gw_main.app), base_url="http://test") as client:
        for content in (b"x" * 17, body()):
            response = await client.post(f"/api/v1/chatbot/{endpoint}", content=content)
            assert response.status_code == 413
            assert response.json()["code"] == "CHAT_BODY_TOO_LARGE"
    assert not gw_main.admission.active


@pytest.mark.asyncio
@pytest.mark.parametrize("first_endpoint", ["chat", "chat/stream"])
async def test_chat_concurrency_is_shared_by_json_and_sse(monkeypatch: pytest.MonkeyPatch, first_endpoint: str) -> None:
    monkeypatch.setattr(settings, "CHATBOT_MAX_INFLIGHT", 1)
    gw_main.admission.buckets.clear()
    is_running = asyncio.Event()
    finish = asyncio.Event()
    closed = asyncio.Event()

    class WaitingClient:
        async def request(self, **kwargs: Any) -> httpx.Response:
            is_running.set()
            await finish.wait()
            return httpx.Response(200, json={"reply": "ok"})

    class WaitingStreamResponse:
        status_code = 200

        async def aiter_bytes(self):
            is_running.set()
            yield b'event: status\ndata: {"message":"waiting"}\n\n'
            await finish.wait()

    class WaitingStream:
        async def __aenter__(self):
            return WaitingStreamResponse()

        async def __aexit__(self, *args):
            closed.set()

    class WaitingStreamClient:
        def __init__(self, timeout):
            pass

        def stream(self, **kwargs):
            return WaitingStream()

        async def aclose(self):
            pass

    monkeypatch.setattr(gw_main.app.state, "http_client", WaitingClient(), raising=False)
    monkeypatch.setattr(gw_main.httpx, "AsyncClient", WaitingStreamClient)
    async with AsyncClient(transport=ASGITransport(app=gw_main.app), base_url="http://test") as client:
        running = asyncio.create_task(client.post(f"/api/v1/chatbot/{first_endpoint}", json={"message": "One"}))
        second_endpoint = "chat/stream" if first_endpoint == "chat" else "chat"
        try:
            await asyncio.wait_for(is_running.wait(), timeout=2)
            busy = await client.post(f"/api/v1/chatbot/{second_endpoint}", json={"message": "Two"})
            assert busy.status_code == 429
            assert busy.json()["code"] == "CHATBOT_BUSY"
        finally:
            finish.set()
            assert (await running).status_code == 200
        if first_endpoint == "chat/stream":
            assert closed.is_set()

        accepted = await client.post("/api/v1/chatbot/chat", json={"message": "Three"})
        assert accepted.status_code == 200
    assert not gw_main.admission.active


@pytest.mark.asyncio
async def test_gateway_timeout_releases_chat_slot(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "CHATBOT_PROXY_TIMEOUT_SECONDS", 0.05)
    gw_main.admission.buckets.clear()

    class SlowClient:
        async def request(self, **kwargs: Any) -> httpx.Response:
            await asyncio.Event().wait()

    monkeypatch.setattr(gw_main.app.state, "http_client", SlowClient(), raising=False)
    async with AsyncClient(transport=ASGITransport(app=gw_main.app), base_url="http://test") as client:
        response = await client.post("/api/v1/chatbot/chat", json={"message": "hello"})
        assert response.status_code == 504
        assert response.json()["code"] == "CHAT_TIMEOUT"
    assert not gw_main.admission.active


@pytest.mark.asyncio
async def test_sse_idle_timeout_sends_terminal_error_and_releases_slot(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "CHATBOT_PROXY_TIMEOUT_SECONDS", 0.1)
    gw_main.admission.buckets.clear()
    closed = asyncio.Event()

    class StalledStream:
        status_code = 200

        async def aiter_bytes(self):
            yield b'event: status\ndata: {"message":"waiting"}\n\n'
            await asyncio.Event().wait()

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            closed.set()

    class StalledStreamClient:
        def __init__(self, timeout):
            pass

        def stream(self, **kwargs):
            return StalledStream()

        async def aclose(self):
            pass

    monkeypatch.setattr(gw_main.httpx, "AsyncClient", StalledStreamClient)
    async with AsyncClient(transport=ASGITransport(app=gw_main.app), base_url="http://test") as client:
        response = await client.post("/api/v1/chatbot/chat/stream", json={"message": "hello"})
        assert response.status_code == 200
        assert "event: error\n" in response.text
        assert '"code": "CHAT_TIMEOUT"' in response.text
    assert closed.is_set()
    assert not gw_main.admission.active
