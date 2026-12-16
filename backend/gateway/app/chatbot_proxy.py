"""Chuyển tiếp SSE với deadline và đóng kết nối upstream khi client rời đi."""

import asyncio
from collections.abc import AsyncGenerator, Awaitable, Callable
import json

from anyio import CancelScope
from fastapi import Request, Response
from fastapi.responses import StreamingResponse
import httpx
from starlette.types import Receive, Scope, Send

from app.chat_admission import admission, chat_error


class ChatbotProxyStreamResponse(StreamingResponse):
    def __init__(self, events: AsyncGenerator[bytes, None], close: Callable[[], Awaitable[None]], request_id: str, deadline: float) -> None:
        self.close = close
        self.deadline = deadline
        super().__init__(events, media_type="text/event-stream", headers={
            "Cache-Control": "no-cache", "X-Request-ID": request_id, "X-Accel-Buffering": "no",
        })

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            # Allow one terminal event to flush after the upstream read deadline.
            async with asyncio.timeout_at(self.deadline + 0.1):
                await super().__call__(scope, receive, send)
        finally:
            with CancelScope(shield=True):
                await self.close()


async def forward_chat_stream(
    request: Request, upstream_base_url: str, request_id: str, headers: dict[str, str], body: bytes,
    hop_headers: set[str], deadline: float, lease: str,
) -> Response:
    path = request.url.path.rstrip("/")
    target_url = f"{upstream_base_url.rstrip('/')}{path}"
    if request.url.query:
        target_url += f"?{request.url.query}"

    stream_client = httpx.AsyncClient(timeout=max(0.001, deadline - asyncio.get_running_loop().time()))
    upstream_ctx = stream_client.stream(method=request.method, url=target_url, headers=headers, content=body)
    try:
        upstream_resp = await upstream_ctx.__aenter__()
    except BaseException as exc:
        with CancelScope(shield=True):
            await stream_client.aclose()
        if isinstance(exc, httpx.TimeoutException):
            return chat_error(504, "CHAT_TIMEOUT", "Lượt chat đã hết thời gian xử lý.", request_id)
        if isinstance(exc, httpx.RequestError):
            return chat_error(502, "UPSTREAM_UNAVAILABLE", "Dịch vụ chatbot hiện không phản hồi.", request_id)
        raise

    async def close_upstream() -> None:
        try:
            await upstream_ctx.__aexit__(None, None, None)
        finally:
            await stream_client.aclose()

    if upstream_resp.status_code != 200:
        try:
            raw_body = await upstream_resp.aread()
            response_headers = {
                key: value for key, value in upstream_resp.headers.items()
                if key.lower() not in hop_headers and key.lower() != "x-request-id"
            }
            response_headers["X-Request-ID"] = request_id
            return Response(content=raw_body, status_code=upstream_resp.status_code, headers=response_headers)
        finally:
            with CancelScope(shield=True):
                await close_upstream()

    async def event_stream():
        chunks = upstream_resp.aiter_bytes()
        try:
            while True:
                async with asyncio.timeout_at(deadline):
                    chunk = await anext(chunks)
                if chunk:
                    yield chunk
        except StopAsyncIteration:
            return
        except (TimeoutError, httpx.TimeoutException):
            message = json.dumps({"code": "CHAT_TIMEOUT", "message": "Lượt chat đã hết thời gian xử lý."}, ensure_ascii=False)
        except httpx.RequestError:
            message = json.dumps({"message": "Dịch vụ chatbot bị gián đoạn."}, ensure_ascii=False)
        yield f"\n\nevent: error\ndata: {message}\n\n".encode()

    async def close() -> None:
        try:
            await close_upstream()
        finally:
            await admission.release(lease)

    return ChatbotProxyStreamResponse(event_stream(), close, request_id, deadline)
