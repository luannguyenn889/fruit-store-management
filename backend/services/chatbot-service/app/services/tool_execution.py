"""Điều phối function calls của mô hình theo ngân sách từng lượt."""

import asyncio
from collections.abc import Mapping
from typing import Any, Dict, List, Tuple

from google.genai import types

from app.services.chat_budget import ChatBudget
from app.services.tool_executor import ToolExecutor


async def _execute_tools_parallel(
    executor: ToolExecutor,
    function_calls: List[Any],
    budget: ChatBudget,
) -> Tuple[List[types.Part], List[Dict[str, Any]]]:
    """Thực thi song song nhiều tool call trong cùng một lượt của Gemini."""
    async def execute(call: Any) -> Dict[str, Any]:
        if call.args is not None and not isinstance(call.args, Mapping):
            return {"error": "INVALID_TOOL_ARGUMENTS"}
        async with budget.tool_slots:
            return await executor.execute(call.name or "", dict(call.args or {}))

    allowed = budget.reserve_tools(len(function_calls))
    results = await budget.wait(asyncio.gather(*(
        execute(call) for call in function_calls[:allowed]
    ), return_exceptions=True))
    results.extend({"error": "TOOL_BUDGET_EXCEEDED"} for _ in function_calls[allowed:])
    parts: List[types.Part] = []
    tool_logs: List[Dict[str, Any]] = []
    for call, res in zip(function_calls, results):
        fn_name = call.name or ""
        if isinstance(res, Exception):
            payload: Dict[str, Any] = {"error": "TOOL_EXECUTION_FAILED"}
            ok = False
        else:
            payload = res
            ok = "error" not in payload
        tool_logs.append({"name": fn_name, "ok": ok})
        part = types.Part.from_function_response(name=fn_name, response={"result": payload})
        if getattr(call, "id", None):
            part.function_response.id = call.id
        parts.append(part)
    return parts, tool_logs


