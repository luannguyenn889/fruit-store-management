"""Giới hạn tốc độ, số lượt và kích thước request riêng cho hai API chat."""

from collections import defaultdict, deque
from enum import IntEnum
from hashlib import sha256
import logging
import time
from uuid import uuid4

from fastapi import Request
from fastapi.responses import JSONResponse

from app.core.config import settings


WINDOW_SECONDS = 60
_ACTIVE_KEY = "fruitstore:{chatbot}:inflight"
_logger = logging.getLogger(__name__)


class AdmissionDecision(IntEnum):
    ACCEPTED = 0
    RATE_LIMITED = 1
    BUSY = 2
    UNAVAILABLE = 3

# Xác nhận cả quota và lease trong một thao tác trên đồng hồ Redis.
_ADMIT = """
local t = redis.call('TIME')
local now = tonumber(t[1]) * 1000 + math.floor(tonumber(t[2]) / 1000)
local window = tonumber(ARGV[1])
local lease = tonumber(ARGV[2])
redis.call('ZREMRANGEBYSCORE', KEYS[1], '-inf', now - window)
redis.call('ZREMRANGEBYSCORE', KEYS[2], '-inf', now)
if redis.call('ZCARD', KEYS[1]) >= tonumber(ARGV[3]) then return 1 end
if redis.call('ZCARD', KEYS[2]) >= tonumber(ARGV[4]) then return 2 end
redis.call('ZADD', KEYS[1], now, ARGV[5])
redis.call('PEXPIRE', KEYS[1], window)
redis.call('ZADD', KEYS[2], now + lease, ARGV[5])
redis.call('PEXPIRE', KEYS[2], lease)
return 0
"""


class ChatAdmission:
    def __init__(self) -> None:
        self.redis = None
        self.buckets: dict[str, deque[float]] = defaultdict(deque)
        self.active: set[str] = set()
        self.next_cleanup = 0.0

    async def start(self) -> None:
        if settings.CHATBOT_REDIS_URL:
            from redis.asyncio import Redis

            self.redis = Redis.from_url(settings.CHATBOT_REDIS_URL, socket_timeout=2, socket_connect_timeout=2)

    async def close(self) -> None:
        if self.redis is not None:
            await self.redis.aclose()
            self.redis = None

    async def acquire(self, actor_key: str) -> tuple[str | None, AdmissionDecision]:
        lease = uuid4().hex
        if self.redis is not None:
            from redis.exceptions import RedisError

            key = sha256(actor_key.encode()).hexdigest()
            try:
                decision = await self.redis.eval(
                    _ADMIT, 2, f"fruitstore:{{chatbot}}:rate:{key}", _ACTIVE_KEY,
                    WINDOW_SECONDS * 1000, int((settings.CHATBOT_PROXY_TIMEOUT_SECONDS + 10) * 1000),
                    settings.CHATBOT_RATE_LIMIT_MAX, settings.CHATBOT_MAX_INFLIGHT, lease,
                )
            except RedisError:
                _logger.warning("Chat admission Redis unavailable")
                return None, AdmissionDecision.UNAVAILABLE
            result = AdmissionDecision(decision)
            return (lease if result == AdmissionDecision.ACCEPTED else None), result
        if settings.CHATBOT_REDIS_URL:
            return None, AdmissionDecision.UNAVAILABLE

        now = time.monotonic()
        cutoff = now - WINDOW_SECONDS
        if now >= self.next_cleanup:
            for key, bucket in list(self.buckets.items()):
                if not bucket or bucket[-1] <= cutoff:
                    del self.buckets[key]
            self.next_cleanup = now + WINDOW_SECONDS
        bucket = self.buckets.get(actor_key, deque())
        while bucket and bucket[0] <= cutoff:
            bucket.popleft()
        if len(bucket) >= settings.CHATBOT_RATE_LIMIT_MAX:
            return None, AdmissionDecision.RATE_LIMITED
        if len(self.active) >= settings.CHATBOT_MAX_INFLIGHT:
            return None, AdmissionDecision.BUSY
        bucket.append(now)
        self.buckets[actor_key] = bucket
        self.active.add(lease)
        return lease, AdmissionDecision.ACCEPTED

    async def release(self, lease: str) -> None:
        if self.redis is None:
            self.active.discard(lease)
            return
        from redis.exceptions import RedisError

        try:
            await self.redis.zrem(_ACTIVE_KEY, lease)
        except RedisError:
            _logger.warning("Chat admission lease could not be released before its expiry")


admission = ChatAdmission()


def chat_error(status: int, code: str, message: str, request_id: str, retry_after: int | None = None) -> JSONResponse:
    headers = {"X-Request-ID": request_id}
    details = {}
    if retry_after is not None:
        headers["Retry-After"] = str(retry_after)
        details["retry_after_seconds"] = retry_after
    return JSONResponse(status_code=status, content={"code": code, "message": message, "details": details}, headers=headers)


async def read_chat_body(request: Request, request_id: str) -> bytes | JSONResponse:
    max_bytes = settings.CHATBOT_MAX_BODY_BYTES
    too_large = chat_error(413, "CHAT_BODY_TOO_LARGE", "Dữ liệu gửi lên vượt kích thước cho phép.", request_id)
    length = request.headers.get("content-length")
    if length is not None:
        try:
            declared = int(length)
            if declared < 0:
                raise ValueError
        except ValueError:
            return chat_error(400, "INVALID_CONTENT_LENGTH", "Kích thước yêu cầu không hợp lệ.", request_id)
        if declared > max_bytes:
            return too_large
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > max_bytes:
            return too_large
        body.extend(chunk)
    return bytes(body)
