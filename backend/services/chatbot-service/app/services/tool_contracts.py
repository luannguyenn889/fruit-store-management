"""Phân quyền và kiểu tham số cho Function Calling."""

from decimal import Decimal
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictInt, model_validator


INTERNAL_INVENTORY_ROLES = {"WAREHOUSE", "MANAGER", "ADMIN"}
INVENTORY_TOOLS = {"get_expiring_lots", "get_low_stock_products", "list_lots", "get_stock_movements"}
Price = Annotated[Decimal, Field(ge=0, max_digits=14, decimal_places=2, allow_inf_nan=False)]
InventoryLimit = Annotated[StrictInt, Field(ge=1, le=30)]


class ToolArguments(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class ProductId(ToolArguments):
    product_id: UUID


class ProductSearch(ToolArguments):
    query: str = Field(default="", max_length=120)
    limit: StrictInt = Field(default=10, ge=1, le=20)
    category_id: UUID | None = None
    min_price: Price | None = None
    max_price: Price | None = None

    @model_validator(mode="after")
    def validate_price_range(self) -> Self:
        if self.min_price is not None and self.max_price is not None and self.min_price > self.max_price:
            raise ValueError("min_price must be less than or equal to max_price")
        return self


class StockSearch(ToolArguments):
    product_id: UUID | None = None
    keyword: str | None = Field(default=None, max_length=120)


class ExpiringLots(ToolArguments):
    days: StrictInt = Field(default=3, ge=1, le=30)


class LowStock(ToolArguments):
    threshold: Annotated[Decimal, Field(ge=0, le=9_999_999, allow_inf_nan=False)] = Decimal("10")


class ListLots(ToolArguments):
    product_id: UUID | None = None
    status: Literal["AVAILABLE", "NEAR_EXPIRY", "EXPIRED", "DEPLETED"] | None = None
    limit: InventoryLimit = 10


class StockMovements(ToolArguments):
    product_id: UUID | None = None
    movement_type: Literal["IN", "SALE_OUT", "WASTE_EXPIRED", "WASTE_DAMAGED", "ADJUSTMENT"] | None = None
    limit: InventoryLimit = 15


class ActivePromotions(ToolArguments):
    channel: Literal["ONLINE", "POS"] = "ONLINE"
    discount_type: Literal["PERCENT", "FIXED_AMOUNT", "FREESHIP", "COMBO"] | None = None


TOOL_ARGUMENTS: dict[str, type[ToolArguments]] = {
    "list_categories": ToolArguments,
    "search_products": ProductSearch,
    "get_product_detail": ProductId,
    "get_price_history": ProductId,
    "check_stock": StockSearch,
    "get_active_promotions": ActivePromotions,
    "get_expiring_lots": ExpiringLots,
    "get_low_stock_products": LowStock,
    "list_lots": ListLots,
    "get_stock_movements": StockMovements,
}
