"""Điều phối tool theo vai trò và kiểm tra tham số trước khi gọi service."""

from typing import Any, Dict, List, Optional

from pydantic import ValidationError

from app.core.config import settings
from app.schemas.chat import RecommendedProduct
from app.services.catalog_tools import CatalogTools
from app.services.inventory_tools import InventoryTools, normalize_vi_text
from app.services.promotion_tools import PromotionTools
from app.services.tool_contracts import INTERNAL_INVENTORY_ROLES, INVENTORY_TOOLS, TOOL_ARGUMENTS
from app.services.tool_http import ToolDataError, ToolHttp, get_shared_http_client


class ToolExecutor:
    """Điều phối tra cứu và gom thẻ sản phẩm của một lượt chat."""

    def __init__(self, user_role: str, user_id: Optional[str], request_id: str) -> None:
        self.user_role = user_role.upper()
        self.user_id = user_id or "00000000-0000-0000-0000-000000000000"
        self.request_id = request_id
        self._collected: Dict[str, RecommendedProduct] = {}
        http = ToolHttp(self._internal_headers(), get_shared_http_client)
        self.catalog = CatalogTools(http, self._upsert_product_card)
        self.inventory = InventoryTools(http, self.catalog, self._upsert_product_card)
        self.promotions = PromotionTools(http)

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
        schema = TOOL_ARGUMENTS.get(name)
        if schema is None:
            return {"error": "UNKNOWN_TOOL"}
        internal = name in INVENTORY_TOOLS
        if internal and self.user_role not in INTERNAL_INVENTORY_ROLES:
            return {"error": "FORBIDDEN"}
        try:
            arguments = schema.model_validate(args).model_dump(mode="json", exclude_none=True)
        except ValidationError as exc:
            fields = sorted({
                issue["loc"][0] for issue in exc.errors() if issue["loc"] and issue["loc"][0] in schema.model_fields
            })
            return {"error": "INVALID_TOOL_ARGUMENTS", "fields": fields}
        if name == "get_active_promotions":
            source: Any = self.promotions
        elif internal or name == "check_stock":
            source = self.inventory
        else:
            source = self.catalog
        try:
            return await getattr(source, name)(**arguments)
        except ToolDataError as exc:
            return {"error": exc.code}
