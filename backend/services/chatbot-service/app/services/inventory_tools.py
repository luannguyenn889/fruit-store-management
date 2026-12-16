"""Tra cứu tồn kho và chỉ gửi các trường cần thiết cho Gemini."""

import asyncio
from collections.abc import Callable
from decimal import Decimal
import time
from typing import Any
import unicodedata

from app.core.config import settings
from app.services.catalog_tools import CatalogTools
from app.services.tool_http import ToolDataError, ToolHttp, object_data, project, rows, valid_id


_stock_cache: tuple[float, list[dict]] | None = None
LOT_FIELDS = ("lot_code", "status", "expiry_date", "days_until_expiry", "available_quantity")
STOCK_FIELDS = ("product_id", "product_name", "sku", "available_quantity")
MOVEMENT_FIELDS = ("created_at", "movement_type", "quantity_change")


def clear_stock_cache() -> None:
    global _stock_cache
    _stock_cache = None


def normalize_vi_text(text: str) -> str:
    decomposed = unicodedata.normalize("NFD", text.lower().replace("đ", "d"))
    return " ".join("".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn").split())


class InventoryTools:
    def __init__(self, http: ToolHttp, catalog: CatalogTools, remember_product: Callable[[dict[str, Any]], None]) -> None:
        self.http = http
        self.catalog = catalog
        self.remember_product = remember_product

    async def _get(self, path: str, params: dict[str, Any] | None = None) -> dict:
        return object_data(await self.http.get("INVENTORY", f"{settings.INVENTORY_SERVICE_URL}/api/v1/inventory{path}", params))

    async def _public_stock(self, product_id: str | None) -> list[dict]:
        global _stock_cache
        if product_id:
            data = await self._get("/stock/public", {"product_id": product_id})
            return rows(data.get("products"))
        now = time.monotonic()
        if _stock_cache is None or now - _stock_cache[0] >= 15:
            data = await self._get("/stock/public")
            _stock_cache = (now, rows(data.get("products")))
        return _stock_cache[1]

    async def check_stock(self, product_id: str | None = None, keyword: str | None = None) -> dict:
        products = await self._public_stock(product_id)
        if not product_id and keyword:
            search_term = normalize_vi_text(keyword)
            matches = [product for product in products if any(
                search_term in normalize_vi_text(str(product.get(field) or ""))
                for field in ("product_name", "sku")
            )]
            if not matches:
                quantities = {str(product.get("product_id")): product.get("available_quantity") for product in products}
                result = await self.catalog.search_products(query=keyword, limit=15)
                matches = [{
                    "product_id": product.get("id"), "sku": product.get("sku"), "product_name": product.get("name"),
                    "available_quantity": quantities.get(str(product.get("id")), "0"),
                } for product in result["products"]]
            products = matches
        items = []
        for product in products[:15]:
            self.remember_product(product)
            status = "CON_HANG" if Decimal(str(product.get("available_quantity") or 0)) > 0 else "HET_HANG"
            items.append({**project(product, STOCK_FIELDS), "status": status})
        return {"items": items}

    async def _product_labels(self, source: list[dict]) -> dict[str, dict]:
        product_ids = list(dict.fromkeys(pid for row in source if (pid := valid_id(row.get("product_id")))))

        async def label(pid: str) -> dict:
            try:
                product = await self.catalog.get_product_detail(pid)
                fields = project(product, ("name", "sku", "unit"))
                if "name" in fields:
                    fields["product_name"] = fields.pop("name")
                return fields
            except ToolDataError:
                return {}

        return dict(zip(product_ids, await asyncio.gather(*(label(pid) for pid in product_ids))))

    @staticmethod
    def _lot_summary(lot: dict, labels: dict[str, dict]) -> dict:
        return {**project(lot, LOT_FIELDS), **labels.get(str(lot.get("product_id")), {})}

    async def get_expiring_lots(self, days: int = 3) -> dict:
        data = await self._get("/lots/expiring", {"days": days})
        near_expiry = rows(data.get("near_expiry_lots"))[:10]
        expired = rows(data.get("expired_lots"))[:10]
        labels = await self._product_labels(near_expiry + expired)
        return {
            **project(data, ("days_threshold", "total_near_expiry", "total_expired")),
            "near_expiry_lots": [self._lot_summary(lot, labels) for lot in near_expiry],
            "expired_lots": [self._lot_summary(lot, labels) for lot in expired],
        }

    async def list_lots(self, limit: int = 10, **filters) -> dict:
        data = await self._get("/lots", {"page": 1, "limit": limit, **filters})
        lots = rows(data.get("items"))[:limit]
        labels = await self._product_labels(lots)
        return {"total": data.get("total", len(lots)), "items": [self._lot_summary(lot, labels) for lot in lots]}

    async def get_low_stock_products(self, threshold: str = "10") -> dict:
        data = await self._get("/stock/summary")
        products = rows(data.get("products"))
        seen = {str(product.get("product_id")) for product in products}
        # Include products without any inventory record in the first Catalog page.
        try:
            catalog = object_data(await self.http.get(
                "CATALOG", f"{settings.CATALOG_SERVICE_URL}/api/v1/catalog/products",
                {"page": 1, "size": 100, "status": "ACTIVE"},
            ))
            products.extend({**product, "product_id": product["id"], "product_name": product.get("name"),
                             "available_quantity": "0"}
                            for product in rows(catalog.get("items")) if product.get("id") and str(product["id"]) not in seen)
        except ToolDataError:
            pass
        def quantity(product: dict) -> Decimal:
            return Decimal(str(product.get("available_quantity") or 0))

        selected = sorted((product for product in products if quantity(product) <= Decimal(threshold)), key=quantity)[:20]
        for product in selected:
            self.remember_product(product)
        return {"threshold": str(threshold), "items": [project(product, STOCK_FIELDS) for product in selected]}

    async def get_stock_movements(self, limit: int = 15, **filters) -> dict:
        data = await self._get("/movements", {"page": 1, "limit": limit, **filters})
        movements = rows(data.get("items"))[:limit]
        lot_ids = list(dict.fromkeys(lot_id for row in movements if (lot_id := valid_id(row.get("lot_id")))))

        async def fetch_lot(lot_id: str) -> dict:
            try:
                return await self._get(f"/lots/{lot_id}")
            except ToolDataError:
                return {}

        lots = dict(zip(lot_ids, await asyncio.gather(*(fetch_lot(lot_id) for lot_id in lot_ids))))
        labels = await self._product_labels(list(lots.values()))
        items = []
        for movement in movements:
            lot = lots.get(str(movement.get("lot_id")), {})
            items.append({
                **project(movement, MOVEMENT_FIELDS),
                **project(lot, ("lot_code",)),
                **labels.get(str(lot.get("product_id")), {}),
            })
        return {"total": data.get("total", len(items)), "items": items}
