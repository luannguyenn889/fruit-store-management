"""
Module: app.order_events_proxy (API Gateway)
Nhiệm vụ: Chuyển tiếp luồng SSE `GET /api/v1/orders/{order_id}/events` từ Order Service (:8004)
          xuống Frontend, giữ nguyên mã lỗi 4xx/5xx và đóng kết nối upstream an toàn khi client ngắt.
"""

from collections.abc import AsyncGenerator, Awaitable, Callable
import json

from anyio import CancelScope
from fastapi import Request, Response
from fastapi.responses import JSONResponse, StreamingResponse
import httpx
from starlette.types import Receive, Scope, Send


class OrderEventsStreamResponse(StreamingResponse):
    """StreamingResponse tự dọn dẹp kết nối upstream SSE khi client rời đi."""

    def __init__(
        self,
        events: AsyncGenerator[bytes, None],
        close: Callable[[], Awaitable[None]],
        request_id: str,
    ) -> None:
        self._close = close
        super().__init__(
            events,
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "X-Request-ID": request_id,
                "X-Accel-Buffering": "no",
            },
        )

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            with CancelScope(shield=True):
                await self._close()


async def forward_order_events_stream(
    request: Request,
    upstream_base_url: str,
    request_id: str,
    headers: dict[str, str],
    hop_headers: set[str],
    http_client_factory=None,
) -> Response:
    """Mở kết nối streaming GET tới Order Service và chuyển tiếp SSE chunks về client."""
    path = request.url.path.rstrip("/")
    target_url = f"{upstream_base_url.rstrip('/')}{path}"
    if request.url.query:
        target_url += f"?{request.url.query}"

    factory = http_client_factory or httpx.AsyncClient
    stream_client = factory(
        timeout=httpx.Timeout(connect=10.0, read=None, write=10.0, pool=10.0)
    )
    upstream_ctx = stream_client.stream(method="GET", url=target_url, headers=headers)
    try:
        upstream_resp = await upstream_ctx.__aenter__()
    except BaseException as exc:
        with CancelScope(shield=True):
            await stream_client.aclose()
        if isinstance(exc, httpx.RequestError):
            return JSONResponse(
                status_code=502,
                content={
                    "code": "UPSTREAM_UNAVAILABLE",
                    "message": "Dịch vụ 'order-service' hiện không phản hồi luồng sự kiện.",
                    "details": {"service": "order-service", "reason": str(exc)},
                },
                headers={"X-Request-ID": request_id},
            )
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
                key: value
                for key, value in upstream_resp.headers.items()
                if key.lower() not in hop_headers and key.lower() != "x-request-id"
            }
            response_headers["X-Request-ID"] = request_id
            return Response(
                content=raw_body,
                status_code=upstream_resp.status_code,
                headers=response_headers,
                media_type=upstream_resp.headers.get("content-type"),
            )
        finally:
            with CancelScope(shield=True):
                await close_upstream()

    async def event_stream() -> AsyncGenerator[bytes, None]:
        try:
            async for chunk in upstream_resp.aiter_bytes():
                if chunk:
                    yield chunk
        except httpx.RequestError:
            err = json.dumps(
                {"code": "STREAM_INTERRUPTED", "message": "Luồng theo dõi đơn hàng bị gián đoạn."},
                ensure_ascii=False,
            )
            yield f"\n\nevent: error\ndata: {err}\n\n".encode("utf-8")

    return OrderEventsStreamResponse(event_stream(), close_upstream, request_id)
