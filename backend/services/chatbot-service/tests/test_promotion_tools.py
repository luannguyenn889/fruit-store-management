"""Unit tests cho tool `get_active_promotions` của Chatbot Service."""

from datetime import datetime, timedelta, timezone
from typing import Any

import pytest

from app.services.chat_prompt import _build_gemini_tools
from app.services.promotion_tools import PromotionTools
from app.services.tool_contracts import TOOL_ARGUMENTS
from app.services.tool_executor import ToolExecutor


class _FakeHttp:
    def __init__(self, payload: Any) -> None:
        self.payload = payload
        self.calls: list[tuple[str, str, dict[str, Any] | None]] = []

    async def get(self, service: str, url: str, params: dict[str, Any] | None = None) -> Any:
        self.calls.append((service, url, params))
        return self.payload


def test_get_active_promotions_is_declared_for_guests() -> None:
    assert "get_active_promotions" in TOOL_ARGUMENTS
    tools = _build_gemini_tools("GUEST")
    names = [decl.name for tool in tools for decl in (tool.function_declarations or [])]
    assert "get_active_promotions" in names


@pytest.mark.asyncio
async def test_promotion_tools_formats_and_hides_uuids() -> None:
    soon = (datetime.now(timezone.utc) + timedelta(hours=24)).isoformat()
    fake_http = _FakeHttp(
        [
            {
                "id": "11111111-1111-1111-1111-111111111111",
                "code": "FLASH20",
                "name": "Flash Sale trái cây mùa hè",
                "description": "Giảm 20% tối đa 50k",
                "discount_type": "PERCENT",
                "discount_value": "20.00",
                "max_discount_amount": "50000.00",
                "min_order_amount": "150000.00",
                "valid_from": datetime.now(timezone.utc).isoformat(),
                "valid_to": soon,
                "remaining_uses": 12,
                "channel": "ONLINE",
                "source_type": "MANUAL",
                "eligible_tiers": ["GOLD", "VIP"],
            }
        ]
    )
    result = await PromotionTools(fake_http).get_active_promotions(channel="ONLINE")
    assert result["total"] == 1
    assert fake_http.calls[0][0] == "ORDER"
    assert "/api/v1/coupons/public" in fake_http.calls[0][1]
    item = result["promotions"][0]
    assert "id" not in item
    assert item["code"] == "FLASH20"
    assert item["discount_label"] == "Giảm 20% (tối đa 50.000đ)"
    assert item["is_expiring_soon"] is True
    assert item["eligible_tiers"] == ["GOLD", "VIP"]


@pytest.mark.asyncio
async def test_tool_executor_routes_get_active_promotions_for_guest() -> None:
    executor = ToolExecutor("GUEST", None, "req-promo-1")
    executor.promotions = PromotionTools(_FakeHttp([]))
    result = await executor.execute("get_active_promotions", {"channel": "ONLINE"})
    assert result["total"] == 0
    assert result["promotions"] == []


@pytest.mark.asyncio
async def test_promotion_tools_includes_sale_products_and_handles_catalog_error() -> None:
    class _MultiHttp:
        def __init__(self, fail_catalog: bool = False) -> None:
            self.fail_catalog = fail_catalog

        async def get(self, service: str, _url: str, _params: dict[str, Any] | None = None) -> Any:
            if service == "CATALOG":
                if self.fail_catalog:
                    raise RuntimeError("catalog down")
                return {
                    "items": [
                        {
                            "name": "Xoài cát Hòa Lộc",
                            "sku": "XOAI-01",
                            "unit": "kg",
                            "price": "100000.00",
                            "effective_price": "70000.00",
                            "sale_type": "EXPIRY_MARKDOWN",
                            "sale_ends_at": "2026-12-26T23:59:59+07:00",
                        }
                    ]
                }
            return []

    ok = await PromotionTools(_MultiHttp(fail_catalog=False)).get_active_promotions()
    assert len(ok["sale_products"]) == 1
    assert ok["sale_products"][0]["discount_percent"] == 30
    assert ok["sale_products"][0]["sale_type"] == "EXPIRY_MARKDOWN"

    fallback = await PromotionTools(_MultiHttp(fail_catalog=True)).get_active_promotions()
    assert fallback["sale_products"] == []
    assert fallback["promotions"] == []
