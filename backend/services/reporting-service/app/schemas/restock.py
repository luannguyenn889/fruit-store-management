"""
Module: app.schemas.restock (Reporting Service)
Nhiệm vụ: Định nghĩa Pydantic v2 DTO cho API gợi ý số lượng nhập hàng & kích cầu.
"""

from datetime import datetime
from decimal import Decimal
from typing import Any, Dict, List, Literal, Optional
from uuid import UUID

from pydantic import BaseModel, Field

RestockClassification = Literal["FAST", "NORMAL", "SLOW", "NO_DATA"]
RestockActionType = Literal[
    "REORDER",
    "REDUCE_NEXT_PO",
    "SPLIT_DELIVERY",
    "REVIEW_SUPPLIER",
    "MARK_OUT_OF_SEASON",
    "EXPIRY_MARKDOWN",
    "COMBO_SUGGEST",
    "FLASH_SALE",
]


class RestockActionItem(BaseModel):
    type: RestockActionType
    label: str
    message: str
    params: Dict[str, Any] = Field(default_factory=dict)


class RestockSuggestionItem(BaseModel):
    product_id: UUID
    sku: str
    name: str
    unit: str
    category_id: Optional[UUID] = None
    status: str
    price: Optional[Decimal] = None
    effective_price: Optional[Decimal] = None
    is_on_sale: bool = False
    sale_type: Optional[str] = None
    shelf_life_days: int
    supplier_id: Optional[UUID] = None
    supplier_name: Optional[str] = None
    lead_time_days: int
    order_cycle_days: int
    last_unit_cost: Optional[Decimal] = None
    ads: Decimal
    dow_factor: Decimal
    available_qty: Decimal
    incoming_po_qty: Decimal
    expiring_soon_qty: Decimal
    min_days_to_expiry: Optional[int] = None
    doc_days: Optional[Decimal] = None
    wastage_rate: Decimal
    classification: RestockClassification
    suggested_qty: Decimal
    spoil_cap_qty: Decimal
    estimated_po_cost: Optional[Decimal] = None
    actions: List[RestockActionItem] = Field(default_factory=list)


class RestockSummaryMetrics(BaseModel):
    total_products: int
    fast_count: int
    normal_count: int
    slow_count: int
    no_data_count: int
    markdown_candidates: int
    reorder_candidates: int


class RestockSuggestionsResponse(BaseModel):
    generated_at: datetime
    params: Dict[str, Any]
    summary: RestockSummaryMetrics
    items: List[RestockSuggestionItem]
    warnings: List[str] = Field(default_factory=list)
