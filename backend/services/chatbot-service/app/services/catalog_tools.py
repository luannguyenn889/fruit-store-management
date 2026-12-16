"""Dữ liệu Catalog được phép đưa vào lời gọi Gemini."""

from collections.abc import Callable
from typing import Any

from app.core.config import settings
from app.services.tool_http import ToolHttp, object_data, project, rows


PRODUCT_FIELDS = (
    "id", "sku", "name", "unit", "price", "origin", "default_shelf_life_days", "storage_condition", "status",
)


class CatalogTools:
    def __init__(self, http: ToolHttp, remember_product: Callable[[dict[str, Any]], None]) -> None:
        self.http = http
        self.remember_product = remember_product

    async def _get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        return await self.http.get("CATALOG", f"{settings.CATALOG_SERVICE_URL}/api/v1/catalog{path}", params)

    async def list_categories(self) -> dict:
        data = await self._get("/categories", {"is_active": "true"})
        return {"categories": [project(category, ("id", "name")) for category in rows(data)[:50]]}

    async def search_products(self, limit: int = 10, **filters) -> dict:
        params = {"page": 1, "size": limit, "status": "ACTIVE"}
        params.update({key: value for key, value in filters.items() if value != ""})
        if "query" in params:
            params["q"] = params.pop("query")
        data = object_data(await self._get("/products", params))
        products = rows(data.get("items"))[:limit]
        for product in products:
            self.remember_product(product)
        return {"total": data.get("total", len(products)), "products": [project(product, PRODUCT_FIELDS) for product in products]}

    async def get_product_detail(self, product_id: str) -> dict:
        product = object_data(await self._get(f"/products/{product_id}"))
        self.remember_product(product)
        return project(product, PRODUCT_FIELDS)

    async def get_price_history(self, product_id: str) -> dict:
        data = await self._get(f"/products/{product_id}/price-history")
        return {"product_id": product_id, "history": [
            project(row, ("old_price", "new_price", "effective_at")) for row in rows(data)[:10]
        ]}
