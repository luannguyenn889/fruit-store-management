"""HTTP giới hạn đồng thời cho các tool tra cứu dữ liệu nội bộ."""

import asyncio
from collections.abc import Callable
from typing import Any
from uuid import UUID

import httpx


_client: httpx.AsyncClient | None = None


def get_shared_http_client() -> httpx.AsyncClient:
    global _client
    if _client is None or _client.is_closed:
        _client = httpx.AsyncClient(timeout=5.0, limits=httpx.Limits(max_connections=32, max_keepalive_connections=12))
    return _client


async def close_shared_http_client() -> None:
    global _client
    if _client is not None:
        await _client.aclose()
        _client = None


class ToolDataError(Exception):
    def __init__(self, code: str) -> None:
        self.code = code


class ToolHttp:
    def __init__(self, headers: dict[str, str], client: Callable[[], httpx.AsyncClient]) -> None:
        self.headers = headers
        self.client = client
        self.slots = asyncio.Semaphore(4)
        self.remaining_requests = 48

    async def get(self, service: str, url: str, params: dict[str, Any] | None = None) -> Any:
        if self.remaining_requests <= 0:
            raise ToolDataError("TOOL_HTTP_LIMIT")
        self.remaining_requests -= 1
        try:
            async with self.slots:
                response = await self.client().get(url, headers=self.headers, params=params)
        except httpx.RequestError as exc:
            raise ToolDataError(f"{service}_UNAVAILABLE") from exc
        if response.status_code == 404:
            raise ToolDataError(f"{service}_NOT_FOUND")
        if response.status_code == 403:
            raise ToolDataError("FORBIDDEN")
        if response.status_code != 200:
            raise ToolDataError(f"{service}_UNAVAILABLE")
        try:
            return response.json()
        except ValueError as exc:
            raise ToolDataError("INVALID_TOOL_DATA") from exc


def object_data(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ToolDataError("INVALID_TOOL_DATA")
    return value


def rows(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        raise ToolDataError("INVALID_TOOL_DATA")
    return [row for row in value if isinstance(row, dict)]


def project(row: dict[str, Any], fields: tuple[str, ...]) -> dict[str, Any]:
    return {
        key: row[key][:240] if isinstance(row[key], str) else row[key]
        for key in fields
        if key in row and isinstance(row[key], (str, int, float, bool))
    }


def valid_id(value: Any) -> str | None:
    try:
        return str(UUID(str(value)))
    except ValueError:
        return None
