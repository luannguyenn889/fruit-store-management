"""
Module: app.services.tool_executor (Chatbot Service)
Nhiệm vụ: Thực thi các Tool (Function Calling) gọi sang `Catalog Service` (:8002)
          và `Inventory Service` (:8003) qua `httpx.AsyncClient` dùng chung,
          hỗ trợ chuẩn hóa tìm kiếm tiếng Việt không dấu, cache TTL ngắn cho tồn kho công khai
          và phân quyền RBAC nghiêm ngặt cho các nghiệp vụ kho nội bộ.
"""

import asyncio
import time
import unicodedata
from typing import Any, Dict, List, Optional, Tuple
import httpx

from app.core.config import settings
from app.schemas.chat import RecommendedProduct

INTERNAL_INVENTORY_ROLES = {"WAREHOUSE", "MANAGER", "ADMIN"}
STOCK_CACHE_TTL_SECONDS = 15.0

_SHARED_HTTP_CLIENT: Optional[httpx.AsyncClient] = None
_STOCK_CACHE: Optional[Tuple[float, List[Dict[str, Any]]]] = None


def normalize_vi_text(text: str) -> str:
    """Chuẩn hóa chuỗi tiếng Việt về chữ thường không dấu để so khớp linh hoạt."""
    if not text:
        return ""
    replaced = text.replace("đ", "d").replace("Đ", "D")
    decomposed = unicodedata.normalize("NFD", replaced)
    stripped = "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")
    return " ".join(stripped.lower().split())


def get_shared_http_client() -> httpx.AsyncClient:
    """Tái sử dụng một AsyncClient dùng chung cho các lời gọi REST nội bộ."""
    global _SHARED_HTTP_CLIENT
    if _SHARED_HTTP_CLIENT is None or _SHARED_HTTP_CLIENT.is_closed:
        _SHARED_HTTP_CLIENT = httpx.AsyncClient(
            timeout=8.0,
            limits=httpx.Limits(max_connections=40, max_keepalive_connections=15),
        )
    return _SHARED_HTTP_CLIENT


async def close_shared_http_client() -> None:
    """Đóng AsyncClient dùng chung khi service tắt."""
    global _SHARED_HTTP_CLIENT
    if _SHARED_HTTP_CLIENT is not None and not _SHARED_HTTP_CLIENT.is_closed:
        await _SHARED_HTTP_CLIENT.aclose()
    _SHARED_HTTP_CLIENT = None


def clear_stock_cache() -> None:
    """Xóa cache tồn kho (hữu ích khi kiểm thử)."""
    global _STOCK_CACHE
    _STOCK_CACHE = None


class ToolExecutor:
    """Bộ thực thi tool đọc dữ liệu thật từ các Enterprise Service."""

    def __init__(self, user_role: str, user_id: Optional[str], request_id: str) -> None:
        self.user_role = user_role.upper()
        self.user_id = user_id or "00000000-0000-0000-0000-000000000000"
        self.request_id = request_id
        self._collected: Dict[str, RecommendedProduct] = {}

    @property
    def recommended_products(self) -> List[RecommendedProduct]:
        """Trả về tối đa 4 thẻ sản phẩm vừa được tra cứu trong lượt hội thoại."""
        return list(self._collected.values())[:4]

    def filter_recommended_products(self, reply_text: str) -> List[RecommendedProduct]:
        """Ưu tiên trả về các thẻ sản phẩm được AI nhắc tới trong câu trả lời."""
        all_items = list(self._collected.values())
        if not all_items:
            return []
        norm_reply = normalize_vi_text(reply_text or "")
        matched = [
            p
            for p in all_items
            if normalize_vi_text(p.name) in norm_reply
            or (p.sku and normalize_vi_text(p.sku) in norm_reply)
        ]
        if matched:
            return matched[:4]
        return all_items[:2]

    def _internal_headers(self) -> Dict[str, str]:
        return {
            "X-Internal-Key": settings.INTERNAL_API_KEY,
            "X-User-Id": self.user_id,
            "X-User-Role": self.user_role,
            "X-Request-ID": self.request_id,
        }

    def _upsert_product_card(self, raw: Dict[str, Any]) -> None:
        pid = str(raw.get("id") or raw.get("product_id") or "").strip()
        name = str(raw.get("name") or raw.get("product_name") or "").strip()
        if not pid or not name:
            return
        images = raw.get("images") or []
        first_image = (
            images[0].get("image_url")
            if images and isinstance(images[0], dict)
            else raw.get("image_url")
        )
        existing = self._collected.get(pid)
        self._collected[pid] = RecommendedProduct(
            id=pid,
            sku=raw.get("sku") or (existing.sku if existing else None),
            name=name,
            unit=raw.get("unit") or (existing.unit if existing else None),
            price=str(raw["price"])
            if raw.get("price") is not None
            else (existing.price if existing else None),
            image_url=first_image or (existing.image_url if existing else None),
            available_quantity=(
                str(raw["available_quantity"])
                if raw.get("available_quantity") is not None
                else (existing.available_quantity if existing else None)
            ),
        )

    async def execute(self, name: str, args: Dict[str, Any]) -> Dict[str, Any]:
        """Điều phối lời gọi tool từ Gemini sang đúng endpoint REST tương ứng."""
        if name == "list_categories":
            return await self._list_categories()
        if name == "search_products":
            return await self._search_products(
                query=str(args.get("query", "")),
                limit=int(args.get("limit", 10)),
                category_id=args.get("category_id"),
                min_price=args.get("min_price"),
                max_price=args.get("max_price"),
            )
        if name == "get_product_detail":
            return await self._get_product_detail(product_id=str(args.get("product_id", "")))
        if name == "get_price_history":
            return await self._get_price_history(product_id=str(args.get("product_id", "")))
        if name == "check_stock":
            return await self._check_stock(
                product_id=args.get("product_id"),
                keyword=args.get("keyword"),
            )
        if name == "get_expiring_lots":
            if self.user_role not in INTERNAL_INVENTORY_ROLES:
                return {
                    "error": "FORBIDDEN",
                    "message": "Chức năng xem lô cận hạn chỉ dành cho Quản lý / Nhân viên kho.",
                }
            return await self._get_expiring_lots(days=int(args.get("days", 3)))
        if name == "get_low_stock_products":
            if self.user_role not in INTERNAL_INVENTORY_ROLES:
                return {
                    "error": "FORBIDDEN",
                    "message": "Chức năng xem cảnh báo tồn kho thấp chỉ dành cho Quản lý / Nhân viên kho.",
                }
            return await self._get_low_stock_products(threshold=float(args.get("threshold", 10)))
        if name == "list_lots":
            if self.user_role not in INTERNAL_INVENTORY_ROLES:
                return {
                    "error": "FORBIDDEN",
                    "message": "Chức năng tra cứu chi tiết lô hàng chỉ dành cho Quản lý / Nhân viên kho.",
                }
            return await self._list_lots(
                product_id=args.get("product_id"),
                status=args.get("status"),
                limit=int(args.get("limit", 10)),
            )
        if name == "get_stock_movements":
            if self.user_role not in INTERNAL_INVENTORY_ROLES:
                return {
                    "error": "FORBIDDEN",
                    "message": "Chức năng xem nhật ký biến động kho chỉ dành cho Quản lý / Nhân viên kho.",
                }
            return await self._get_stock_movements(
                product_id=args.get("product_id"),
                movement_type=args.get("movement_type"),
                limit=int(args.get("limit", 15)),
            )

        return {"error": "UNKNOWN_TOOL", "message": f"Tool '{name}' không được hỗ trợ."}

    async def _list_categories(self) -> Dict[str, Any]:
        try:
            client = get_shared_http_client()
            resp = await client.get(
                f"{settings.CATALOG_SERVICE_URL}/api/v1/catalog/categories",
                headers=self._internal_headers(),
                params={"is_active": "true"},
            )
            if resp.status_code != 200:
                return {"error": f"CATALOG_HTTP_{resp.status_code}"}
            raw_list = resp.json()
            categories = [
                {
                    "id": c.get("id"),
                    "name": c.get("name"),
                    "slug": c.get("slug"),
                    "description": c.get("description"),
                }
                for c in raw_list
                if isinstance(c, dict)
            ]
            return {"categories": categories}
        except httpx.RequestError as exc:
            return {"error": "CATALOG_UNAVAILABLE", "detail": str(exc)}

    async def _search_products(
        self,
        query: str,
        limit: int = 10,
        category_id: Optional[str] = None,
        min_price: Optional[Any] = None,
        max_price: Optional[Any] = None,
    ) -> Dict[str, Any]:
        params: Dict[str, Any] = {"page": 1, "size": max(1, min(limit, 20)), "status": "ACTIVE"}
        if query.strip():
            params["q"] = query.strip()
        if category_id:
            params["category_id"] = str(category_id).strip()
        if min_price is not None:
            params["min_price"] = str(min_price)
        if max_price is not None:
            params["max_price"] = str(max_price)
        try:
            client = get_shared_http_client()
            resp = await client.get(
                f"{settings.CATALOG_SERVICE_URL}/api/v1/catalog/products",
                headers=self._internal_headers(),
                params=params,
            )
            if resp.status_code != 200:
                return {"error": f"CATALOG_HTTP_{resp.status_code}"}
            data = resp.json()
            raw_items = data.get("items", [])

            # Nếu tìm có dấu trên backend không ra, thử lọc mềm không dấu trên tập ACTIVE
            if query.strip() and not raw_items and not category_id:
                norm_q = normalize_vi_text(query)
                fallback_resp = await client.get(
                    f"{settings.CATALOG_SERVICE_URL}/api/v1/catalog/products",
                    headers=self._internal_headers(),
                    params={"page": 1, "size": 100, "status": "ACTIVE"},
                )
                if fallback_resp.status_code == 200:
                    all_active = fallback_resp.json().get("items", [])
                    raw_items = [
                        p
                        for p in all_active
                        if norm_q in normalize_vi_text(str(p.get("name", "")))
                        or norm_q in normalize_vi_text(str(p.get("sku", "")))
                        or norm_q in normalize_vi_text(str(p.get("origin", "")))
                    ][: max(1, min(limit, 20))]

            items = []
            for p in raw_items:
                self._upsert_product_card(p)
                items.append(
                    {
                        "id": p.get("id"),
                        "sku": p.get("sku"),
                        "name": p.get("name"),
                        "unit": p.get("unit"),
                        "price": p.get("price"),
                        "origin": p.get("origin"),
                        "shelf_life_days": p.get("shelf_life_days") or p.get("default_shelf_life_days"),
                        "storage_condition": p.get("storage_condition"),
                    }
                )
            return {"total": data.get("total", len(items)) if items == data.get("items", []) else len(items), "products": items}
        except httpx.RequestError as exc:
            return {"error": "CATALOG_UNAVAILABLE", "detail": str(exc)}

    async def _get_product_detail(self, product_id: str) -> Dict[str, Any]:
        if not product_id.strip():
            return {"error": "INVALID_PRODUCT_ID"}
        try:
            client = get_shared_http_client()
            resp = await client.get(
                f"{settings.CATALOG_SERVICE_URL}/api/v1/catalog/products/{product_id.strip()}",
                headers=self._internal_headers(),
            )
            if resp.status_code != 200:
                return {"error": f"CATALOG_HTTP_{resp.status_code}"}
            detail = resp.json()
            self._upsert_product_card(detail)
            return detail
        except httpx.RequestError as exc:
            return {"error": "CATALOG_UNAVAILABLE", "detail": str(exc)}

    async def _get_price_history(self, product_id: str) -> Dict[str, Any]:
        if not product_id.strip():
            return {"error": "INVALID_PRODUCT_ID"}
        try:
            client = get_shared_http_client()
            resp = await client.get(
                f"{settings.CATALOG_SERVICE_URL}/api/v1/catalog/products/{product_id.strip()}/price-history",
                headers=self._internal_headers(),
            )
            if resp.status_code != 200:
                return {"error": f"CATALOG_HTTP_{resp.status_code}"}
            records = resp.json()
            return {"product_id": product_id.strip(), "history": records[:10] if isinstance(records, list) else records}
        except httpx.RequestError as exc:
            return {"error": "CATALOG_UNAVAILABLE", "detail": str(exc)}

    async def _get_public_stock_cached(self) -> Tuple[Optional[List[Dict[str, Any]]], Optional[Dict[str, Any]]]:
        global _STOCK_CACHE
        now = time.monotonic()
        if _STOCK_CACHE and (now - _STOCK_CACHE[0]) < STOCK_CACHE_TTL_SECONDS:
            return _STOCK_CACHE[1], None

        try:
            client = get_shared_http_client()
            resp = await client.get(
                f"{settings.INVENTORY_SERVICE_URL}/api/v1/inventory/stock/public",
                headers=self._internal_headers(),
            )
            if resp.status_code != 200:
                return None, {"error": f"INVENTORY_HTTP_{resp.status_code}"}
            products: List[Dict[str, Any]] = resp.json().get("products", [])
            _STOCK_CACHE = (now, products)
            return products, None
        except httpx.RequestError as exc:
            return None, {"error": "INVENTORY_UNAVAILABLE", "detail": str(exc)}

    async def _check_stock(
        self, product_id: Optional[str] = None, keyword: Optional[str] = None
    ) -> Dict[str, Any]:
        if product_id:
            try:
                client = get_shared_http_client()
                resp = await client.get(
                    f"{settings.INVENTORY_SERVICE_URL}/api/v1/inventory/stock/public",
                    headers=self._internal_headers(),
                    params={"product_id": str(product_id).strip()},
                )
                if resp.status_code != 200:
                    return {"error": f"INVENTORY_HTTP_{resp.status_code}"}
                filtered: List[Dict[str, Any]] = resp.json().get("products", [])
            except httpx.RequestError as exc:
                return {"error": "INVENTORY_UNAVAILABLE", "detail": str(exc)}
        else:
            products, err = await self._get_public_stock_cached()
            if err is not None:
                return err
            assert products is not None
            filtered = products
            if keyword:
                norm_kw = normalize_vi_text(keyword)
                filtered = [
                    p
                    for p in filtered
                    if norm_kw in normalize_vi_text(str(p.get("product_name") or ""))
                    or norm_kw in normalize_vi_text(str(p.get("sku") or ""))
                ]
                # Fallback join từ Catalog nếu Inventory chưa trả kèm product_name/sku
                if not filtered:
                    stock_by_pid = {
                        str(p.get("product_id")): p
                        for p in products
                        if p.get("product_id")
                    }
                    cat_res = await self._search_products(query=keyword, limit=15)
                    for cp in cat_res.get("products", []):
                        cpid = str(cp.get("id") or "")
                        st = stock_by_pid.get(cpid)
                        filtered.append(
                            {
                                "product_id": cpid,
                                "sku": cp.get("sku"),
                                "product_name": cp.get("name"),
                                "available_quantity": st.get("available_quantity") if st else "0",
                            }
                        )

        result_items = []
        for p in filtered[:15]:
            self._upsert_product_card(p)
            result_items.append(
                {
                    "product_id": p.get("product_id"),
                    "sku": p.get("sku"),
                    "product_name": p.get("product_name"),
                    "available_quantity": p.get("available_quantity"),
                    "status": "CON_HANG"
                    if float(p.get("available_quantity") or 0) > 0
                    else "HET_HANG",
                }
            )
        return {"items": result_items}

    async def _get_expiring_lots(self, days: int = 3) -> Dict[str, Any]:
        try:
            client = get_shared_http_client()
            resp = await client.get(
                f"{settings.INVENTORY_SERVICE_URL}/api/v1/inventory/lots/expiring",
                headers=self._internal_headers(),
                params={"days": max(1, min(days, 30))},
            )
            if resp.status_code != 200:
                return {"error": f"INVENTORY_HTTP_{resp.status_code}"}
            return resp.json()
        except httpx.RequestError as exc:
            return {"error": "INVENTORY_UNAVAILABLE", "detail": str(exc)}

    async def _get_low_stock_products(self, threshold: float = 10.0) -> Dict[str, Any]:
        try:
            client = get_shared_http_client()
            resp = await client.get(
                f"{settings.INVENTORY_SERVICE_URL}/api/v1/inventory/stock/summary",
                headers=self._internal_headers(),
            )
            if resp.status_code != 200:
                return {"error": f"INVENTORY_HTTP_{resp.status_code}"}
            products = resp.json().get("products", [])
            safe_threshold = max(0.0, threshold)

            seen_pids: set[str] = set()
            low_items: List[Dict[str, Any]] = []
            for p in products:
                pid = str(p.get("product_id") or "")
                if pid:
                    seen_pids.add(pid)
                qty = float(p.get("available_quantity") or 0)
                if qty <= safe_threshold:
                    self._upsert_product_card(p)
                    low_items.append(
                        {
                            "product_id": p.get("product_id"),
                            "sku": p.get("sku"),
                            "product_name": p.get("product_name"),
                            "available_quantity": p.get("available_quantity"),
                            "_sort_qty": qty,
                        }
                    )

            # Bổ sung sản phẩm ACTIVE chưa có lô nào trong Inventory (tồn = 0)
            try:
                cat_resp = await client.get(
                    f"{settings.CATALOG_SERVICE_URL}/api/v1/catalog/products",
                    headers=self._internal_headers(),
                    params={"page": 1, "size": 100, "status": "ACTIVE"},
                )
                if cat_resp.status_code == 200:
                    for cp in cat_resp.json().get("items", []):
                        cpid = str(cp.get("id") or "")
                        if cpid and cpid not in seen_pids:
                            card_payload = dict(cp)
                            card_payload["available_quantity"] = "0"
                            self._upsert_product_card(card_payload)
                            low_items.append(
                                {
                                    "product_id": cpid,
                                    "sku": cp.get("sku"),
                                    "product_name": cp.get("name"),
                                    "available_quantity": "0",
                                    "_sort_qty": 0.0,
                                }
                            )
            except httpx.RequestError:
                pass

            low_items.sort(key=lambda item: item["_sort_qty"])
            cleaned = [
                {k: v for k, v in item.items() if k != "_sort_qty"}
                for item in low_items[:20]
            ]
            return {"threshold": safe_threshold, "items": cleaned}
        except httpx.RequestError as exc:
            return {"error": "INVENTORY_UNAVAILABLE", "detail": str(exc)}

    async def _list_lots(
        self,
        product_id: Optional[str] = None,
        status: Optional[str] = None,
        limit: int = 10,
    ) -> Dict[str, Any]:
        params: Dict[str, Any] = {"page": 1, "limit": max(1, min(limit, 30))}
        if product_id and str(product_id).strip():
            params["product_id"] = str(product_id).strip()
        if status and str(status).strip():
            params["status"] = str(status).strip().upper()
        try:
            client = get_shared_http_client()
            resp = await client.get(
                f"{settings.INVENTORY_SERVICE_URL}/api/v1/inventory/lots",
                headers=self._internal_headers(),
                params=params,
            )
            if resp.status_code != 200:
                return {"error": f"INVENTORY_HTTP_{resp.status_code}"}
            return resp.json()
        except httpx.RequestError as exc:
            return {"error": "INVENTORY_UNAVAILABLE", "detail": str(exc)}

    async def _fetch_lot_meta(self, lot_id: str) -> Tuple[str, Dict[str, Any]]:
        try:
            client = get_shared_http_client()
            resp = await client.get(
                f"{settings.INVENTORY_SERVICE_URL}/api/v1/inventory/lots/{lot_id}",
                headers=self._internal_headers(),
            )
            if resp.status_code == 200:
                return lot_id, resp.json()
        except httpx.RequestError:
            pass
        return lot_id, {}

    async def _fetch_product_meta(self, product_id: str) -> Tuple[str, Dict[str, Any]]:
        try:
            client = get_shared_http_client()
            resp = await client.get(
                f"{settings.CATALOG_SERVICE_URL}/api/v1/catalog/products/{product_id}",
                headers=self._internal_headers(),
            )
            if resp.status_code == 200:
                return product_id, resp.json()
        except httpx.RequestError:
            pass
        return product_id, {}

    async def _fetch_order_code(self, order_id: str) -> Tuple[str, Optional[str]]:
        try:
            client = get_shared_http_client()
            resp = await client.get(
                f"{settings.ORDER_SERVICE_URL}/api/v1/orders/{order_id}",
                headers=self._internal_headers(),
            )
            if resp.status_code == 200:
                return order_id, resp.json().get("order_code")
        except httpx.RequestError:
            pass
        return order_id, None

    async def _get_stock_movements(
        self,
        product_id: Optional[str] = None,
        movement_type: Optional[str] = None,
        limit: int = 15,
    ) -> Dict[str, Any]:
        params: Dict[str, Any] = {"page": 1, "limit": max(1, min(limit, 30))}
        if product_id and str(product_id).strip():
            params["product_id"] = str(product_id).strip()
        if movement_type and str(movement_type).strip():
            params["movement_type"] = str(movement_type).strip().upper()
        try:
            client = get_shared_http_client()
            resp = await client.get(
                f"{settings.INVENTORY_SERVICE_URL}/api/v1/inventory/movements",
                headers=self._internal_headers(),
                params=params,
            )
            if resp.status_code != 200:
                return {"error": f"INVENTORY_HTTP_{resp.status_code}"}
            data = resp.json()
        except httpx.RequestError as exc:
            return {"error": "INVENTORY_UNAVAILABLE", "detail": str(exc)}

        raw_items = data.get("items", [])
        if not isinstance(raw_items, list) or not raw_items:
            return data

        lot_ids = list({str(m["lot_id"]) for m in raw_items if m.get("lot_id")})
        order_ids = list(
            {
                str(m["reference_id"])
                for m in raw_items
                if str(m.get("reference_type") or "").upper() == "ORDER" and m.get("reference_id")
            }
        )

        lot_results, order_results = await asyncio.gather(
            asyncio.gather(*(self._fetch_lot_meta(lid) for lid in lot_ids)),
            asyncio.gather(*(self._fetch_order_code(oid) for oid in order_ids)),
        )
        lot_map: Dict[str, Dict[str, Any]] = dict(lot_results)
        order_map: Dict[str, Optional[str]] = dict(order_results)

        product_ids = list(
            {
                str(lot["product_id"])
                for lot in lot_map.values()
                if lot.get("product_id")
            }
        )
        prod_results = await asyncio.gather(*(self._fetch_product_meta(pid) for pid in product_ids))
        prod_map: Dict[str, Dict[str, Any]] = dict(prod_results)

        enriched_items: List[Dict[str, Any]] = []
        for m in raw_items:
            lot = lot_map.get(str(m.get("lot_id") or ""), {})
            prod = prod_map.get(str(lot.get("product_id") or ""), {})
            if prod:
                self._upsert_product_card(prod)
            ref_type = str(m.get("reference_type") or "").upper()
            ref_id = str(m.get("reference_id") or "")
            order_code = order_map.get(ref_id) if ref_type == "ORDER" and ref_id else None

            entry: Dict[str, Any] = {
                "created_at": m.get("created_at"),
                "movement_type": m.get("movement_type"),
                "product_name": prod.get("name"),
                "sku": prod.get("sku"),
                "unit": prod.get("unit"),
                "lot_code": lot.get("lot_code"),
                "quantity_change": m.get("quantity_change"),
                "reference_type": m.get("reference_type"),
                "reason": m.get("reason"),
            }
            if order_code:
                entry["order_code"] = order_code
            enriched_items.append(entry)

        return {
            "total": data.get("total", len(enriched_items)),
            "items": enriched_items,
        }
