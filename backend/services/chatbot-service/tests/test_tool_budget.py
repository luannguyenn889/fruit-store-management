"""Hồi quy giới hạn tool và dữ liệu gửi sang Gemini."""

import asyncio
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest

from app.core.config import settings
from app.services import inventory_tools, tool_executor
from app.services.chat_budget import ChatBudget, ModelAttemptLimit
from app.services.gemini_transport import _generate_with_fallback, clear_model_cooldowns
from app.services.tool_execution import _execute_tools_parallel


@pytest.mark.asyncio
async def test_tool_budget_caps_total_and_parallel_work(monkeypatch) -> None:
    monkeypatch.setattr(settings, "CHATBOT_MAX_TOOL_CALLS", 4)
    budget = ChatBudget()
    running = peak = called = 0

    async def execute(name, arguments):
        nonlocal running, peak, called
        running += 1
        called += 1
        peak = max(peak, running)
        await asyncio.sleep(0)
        running -= 1
        return {"name": name}

    executor = SimpleNamespace(execute=execute)
    calls = [SimpleNamespace(name="check_stock", args={}, id=str(index)) for index in range(8)]
    first, _ = await _execute_tools_parallel(executor, calls[:6], budget)
    second, _ = await _execute_tools_parallel(executor, calls[6:], budget)
    assert (called, peak) == (4, 3)
    assert [part.function_response.id for part in first + second] == [call.id for call in calls]
    assert all(part.function_response.response["result"]["error"] == "TOOL_BUDGET_EXCEEDED"
               for part in first[4:] + second)


@pytest.mark.asyncio
async def test_model_fallback_cannot_exceed_attempt_budget(monkeypatch) -> None:
    monkeypatch.setattr(settings, "CHATBOT_MAX_MODEL_ATTEMPTS", 1)
    monkeypatch.setattr(settings, "GEMINI_MODEL", "test-primary")
    monkeypatch.setattr(settings, "GEMINI_FALLBACK_MODELS", "test-fallback")
    clear_model_cooldowns()
    attempted = []

    async def generate_content(model, **kwargs):
        attempted.append(model)
        raise RuntimeError("503 UNAVAILABLE")

    client = SimpleNamespace(aio=SimpleNamespace(models=SimpleNamespace(generate_content=generate_content)))
    try:
        with pytest.raises(ModelAttemptLimit):
            await _generate_with_fallback(client, [], None, ChatBudget())
    finally:
        clear_model_cooldowns()
    assert attempted == ["test-primary"]


@pytest.mark.asyncio
async def test_search_keeps_filters_and_tools_only_return_allowed_fields(monkeypatch) -> None:
    inventory_tools.clear_stock_cache()
    product_id, category_id, lot_id = (str(uuid4()) for _ in range(3))
    calls = []
    lot = {
        "lot_code": "LO-01", "status": "NEAR_EXPIRY", "expiry_date": "2026-12-17",
        "available_quantity": "5", "product_id": product_id, "supplier_id": "private", "unit_cost": "100",
    }

    class FakeHttp:
        async def get(self, url, headers=None, params=None):
            calls.append((url, params))
            if url.endswith("/lots/expiring"):
                return httpx.Response(200, json={"near_expiry_lots": [lot], "expired_lots": [], "total_near_expiry": 1})
            if url.endswith("/movements"):
                return httpx.Response(200, json={"items": [{
                    "lot_id": lot_id, "movement_type": "SALE_OUT", "quantity_change": "-1",
                    "reason": "internal memo", "reference_id": "private", "order_code": "PRIVATE",
                }]})
            if url.endswith(f"/lots/{lot_id}"):
                return httpx.Response(200, json=lot)
            if url.endswith(f"/products/{product_id}"):
                return httpx.Response(200, json={"id": product_id, "name": "Xoài", "sku": "XOAI"})
            if url.endswith("/products"):
                return httpx.Response(200, json={"total": 0, "items": []})
            raise AssertionError("Unexpected downstream request")

    monkeypatch.setattr(tool_executor, "get_shared_http_client", FakeHttp)
    executor = tool_executor.ToolExecutor("MANAGER", None, "test")
    search = {"query": "xoai", "category_id": category_id, "min_price": 20000, "max_price": 50000, "limit": 3}
    assert await executor.execute("search_products", search) == {"total": 0, "products": []}
    assert len(calls) == 1
    assert calls[0][1] == {"q": "xoai", "category_id": category_id, "min_price": "20000", "max_price": "50000",
                          "page": 1, "size": 3, "status": "ACTIVE"}
    for name, args in [
        ("search_products", {"min_price": 50000, "max_price": 10000}),
        ("get_product_detail", {"product_id": "not-a-uuid"}),
        ("get_expiring_lots", {"days": 31}),
        ("get_stock_movements", {"limit": True}),
    ]:
        assert (await executor.execute(name, args))["error"] == "INVALID_TOOL_ARGUMENTS"
    assert len(calls) == 1

    expiring = await executor.execute("get_expiring_lots", {"days": 3})
    assert expiring["near_expiry_lots"] == [{
        "lot_code": "LO-01", "status": "NEAR_EXPIRY", "expiry_date": "2026-12-17", "available_quantity": "5",
        "product_name": "Xoài", "sku": "XOAI",
    }]
    movements = await executor.execute("get_stock_movements", {"movement_type": "SALE_OUT"})
    assert movements["items"] == [{
        "movement_type": "SALE_OUT", "quantity_change": "-1", "lot_code": "LO-01", "product_name": "Xoài", "sku": "XOAI",
    }]
    assert all("/orders/" not in url for url, _ in calls)
