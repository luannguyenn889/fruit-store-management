"""Giới hạn lượt AI và tổng công việc tính từ khi bắt đầu xử lý mô hình."""

import asyncio
from collections.abc import AsyncGenerator, Awaitable
from contextlib import aclosing
from typing import TypeVar

from app.core.config import settings
from app.core.exceptions import AppError


_active_turns = 0
T = TypeVar("T")


def acquire_worker_slot() -> None:
    global _active_turns
    if _active_turns >= settings.CHATBOT_WORKER_SLOTS:
        raise AppError(429, "CHATBOT_BUSY", "Trợ lý đang xử lý nhiều lượt chat. Vui lòng thử lại sau.")
    _active_turns += 1


def release_worker_slot() -> None:
    global _active_turns
    _active_turns -= 1


class ModelAttemptLimit(Exception):
    pass


class ChatBudget:
    def __init__(self) -> None:
        self.deadline = asyncio.get_running_loop().time() + settings.CHATBOT_TURN_SECONDS
        self.remaining_tools = settings.CHATBOT_MAX_TOOL_CALLS
        self.remaining_models = settings.CHATBOT_MAX_MODEL_ATTEMPTS
        self.tool_slots = asyncio.Semaphore(3)

    def use_model_attempt(self) -> None:
        if self.remaining_models <= 0:
            raise ModelAttemptLimit
        self.remaining_models -= 1

    def reserve_tools(self, requested: int) -> int:
        allowed = min(requested, self.remaining_tools)
        self.remaining_tools -= allowed
        return allowed

    async def wait(self, operation: Awaitable[T]) -> T:
        async with asyncio.timeout_at(self.deadline):
            return await operation

    async def stream(self, events: AsyncGenerator[T, None]) -> AsyncGenerator[T, None]:
        async with aclosing(events):
            while True:
                try:
                    event = await self.wait(anext(events))
                except StopAsyncIteration:
                    return
                yield event
