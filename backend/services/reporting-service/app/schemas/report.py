"""
Module: app.schemas.report (Reporting Service)
Nhiệm vụ: Định nghĩa các Pydantic v2 DTO cho 5 nhóm API Báo cáo & Dashboard
          của Thành viên 3 (FR-F01..FR-F05, NFR-K04, NFR-P05):
          1. Báo cáo Doanh thu Ngày/Tuần/Tháng (`/reports/revenue`).
          2. Top sản phẩm bán chạy (`/reports/top-products`).
          3. Tổng hợp tồn kho & lô sắp hết hạn (`/reports/inventory-summary`).
          4. Báo cáo chi tiết hao hụt (`/reports/wastage`).
          5. Dashboard KPIs tổng hợp (`/reports/dashboard`).
          Sử dụng hoàn toàn `Decimal` cho tiền tệ (`NUMERIC(14,2)`) và khối lượng
          (`NUMERIC(10,3)`), tuyệt đối không dùng `float`.
"""

from datetime import date
from decimal import Decimal
from typing import List, Literal, Optional
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.sync import SyncCheckpointItem

RevenuePeriodLiteral = Literal["day", "week", "month"]
TopProductSortLiteral = Literal["revenue", "quantity"]


# =============================================================================
# 1. BÁO CÁO DOANH THU NGÀY / TUẦN / THÁNG (FR-F01)
# =============================================================================
class RevenueSummaryMetrics(BaseModel):
    """Chỉ số tổng hợp doanh thu và đơn hàng trong toàn bộ khoảng thời gian lọc."""

    total_orders: int = 0
    pos_orders: int = 0
    online_orders: int = 0
    cancelled_orders: int = 0
    gross_revenue: Decimal = Field(
        default=Decimal("0.00"), max_digits=14, decimal_places=2
    )
    discount_total: Decimal = Field(
        default=Decimal("0.00"), max_digits=14, decimal_places=2
    )
    net_revenue: Decimal = Field(
        default=Decimal("0.00"), max_digits=14, decimal_places=2
    )


class RevenueBucketItem(BaseModel):
    """Một điểm dữ liệu doanh thu gom theo kỳ (`day`, `week` hoặc `month`)."""

    bucket: str
    label: str
    total_orders: int = 0
    pos_orders: int = 0
    online_orders: int = 0
    cancelled_orders: int = 0
    gross_revenue: Decimal = Field(..., max_digits=14, decimal_places=2)
    discount_total: Decimal = Field(..., max_digits=14, decimal_places=2)
    net_revenue: Decimal = Field(..., max_digits=14, decimal_places=2)


class DailyRevenueItem(BaseModel):
    """Dữ liệu doanh thu từng ngày (phục vụ bảng chi tiết & biểu đồ Frontend)."""

    report_date: date
    total_orders: int = 0
    pos_orders: int = 0
    online_orders: int = 0
    cancelled_orders: int = 0
    gross_revenue: Decimal = Field(..., max_digits=14, decimal_places=2)
    discount_total: Decimal = Field(..., max_digits=14, decimal_places=2)
    net_revenue: Decimal = Field(..., max_digits=14, decimal_places=2)

    model_config = ConfigDict(from_attributes=True)


class RevenueReportResponse(BaseModel):
    """Phản hồi API `GET /api/v1/reports/revenue`."""

    period: RevenuePeriodLiteral
    from_date: date
    to_date: date
    summary: RevenueSummaryMetrics
    series: List[RevenueBucketItem] = Field(default_factory=list)
    # Các trường phẳng tương thích trực tiếp với giao diện Angular `/reports`
    total_orders: int = 0
    pos_orders: int = 0
    online_orders: int = 0
    cancelled_orders: int = 0
    gross_revenue: Decimal = Field(
        default=Decimal("0.00"), max_digits=14, decimal_places=2
    )
    discount_total: Decimal = Field(
        default=Decimal("0.00"), max_digits=14, decimal_places=2
    )
    net_revenue: Decimal = Field(
        default=Decimal("0.00"), max_digits=14, decimal_places=2
    )
    daily: List[DailyRevenueItem] = Field(default_factory=list)


# =============================================================================
# 2. TOP SẢN PHẨM BÁN CHẠY (FR-F02)
# =============================================================================
class TopProductItem(BaseModel):
    """Thông tin xếp hạng một sản phẩm trái cây bán chạy."""

    product_id: UUID
    product_sku: str
    product_name: str
    unit: str
    quantity_sold: Decimal = Field(..., max_digits=10, decimal_places=3)
    revenue: Decimal = Field(..., max_digits=14, decimal_places=2)
    estimated_cogs: Decimal = Field(..., max_digits=14, decimal_places=2)
    gross_profit: Decimal = Field(..., max_digits=14, decimal_places=2)


class TopProductsResponse(BaseModel):
    """Phản hồi API `GET /api/v1/reports/top-products`."""

    from_date: date
    to_date: date
    sort_by: TopProductSortLiteral
    total: int
    items: List[TopProductItem] = Field(default_factory=list)


# =============================================================================
# 3. TỔNG HỢP TỒN KHO & LÔ SẮP HẾT HẠN (FR-F03)
# =============================================================================
class InventorySnapshotItem(BaseModel):
    """Thông tin tồn kho tổng hợp của từng sản phẩm trong Read-Model."""

    product_id: UUID
    product_name: str
    total_remaining: Decimal = Field(..., max_digits=10, decimal_places=3)
    total_reserved: Decimal = Field(..., max_digits=10, decimal_places=3)
    available_qty: Decimal = Field(..., max_digits=10, decimal_places=3)
    expiring_soon_qty: Decimal = Field(..., max_digits=10, decimal_places=3)
    inventory_value: Decimal = Field(..., max_digits=14, decimal_places=2)


class ExpiringLotItem(BaseModel):
    """Thông tin lô hàng sắp hết hạn (<= N ngày)."""

    lot_id: UUID
    lot_code: str
    product_id: UUID
    product_name: str
    expiry_date: date
    days_remaining: int
    remaining_quantity: Decimal = Field(..., max_digits=10, decimal_places=3)
    unit: str = "kg"
    unit_cost: Decimal = Field(
        default=Decimal("0.00"), max_digits=14, decimal_places=2
    )


class InventorySummaryResponse(BaseModel):
    """Phản hồi API `GET /api/v1/reports/inventory-summary`."""

    snapshot_date: date
    expiring_days: int
    total_products: int
    total_remaining: Decimal = Field(..., max_digits=12, decimal_places=3)
    total_reserved: Decimal = Field(..., max_digits=12, decimal_places=3)
    total_available: Decimal = Field(..., max_digits=12, decimal_places=3)
    total_inventory_value: Decimal = Field(..., max_digits=14, decimal_places=2)
    inventory_value: Decimal = Field(..., max_digits=14, decimal_places=2)
    expiring_soon_qty: Decimal = Field(..., max_digits=12, decimal_places=3)
    expiring_soon_count: int
    items: List[InventorySnapshotItem] = Field(default_factory=list)
    expiring_soon_lots: List[ExpiringLotItem] = Field(default_factory=list)


# =============================================================================
# 4. CHI TIẾT HAO HỤT & HỦY HÀNG (FR-F04)
# =============================================================================
class WastageSummaryMetrics(BaseModel):
    """Tổng khối lượng và giá trị thiệt hại do hết hạn / hư hỏng."""

    total_expired_quantity: Decimal = Field(
        default=Decimal("0.000"), max_digits=12, decimal_places=3
    )
    total_damaged_quantity: Decimal = Field(
        default=Decimal("0.000"), max_digits=12, decimal_places=3
    )
    total_loss_cost: Decimal = Field(
        default=Decimal("0.00"), max_digits=14, decimal_places=2
    )


class WastageByDateItem(BaseModel):
    """Thống kê hao hụt gom theo từng ngày."""

    report_date: date
    expired_quantity: Decimal = Field(..., max_digits=12, decimal_places=3)
    damaged_quantity: Decimal = Field(..., max_digits=12, decimal_places=3)
    total_loss_cost: Decimal = Field(..., max_digits=14, decimal_places=2)


class WastageByProductItem(BaseModel):
    """Thống kê hao hụt gom theo từng sản phẩm."""

    product_id: UUID
    product_name: str
    unit: str
    expired_quantity: Decimal = Field(..., max_digits=12, decimal_places=3)
    damaged_quantity: Decimal = Field(..., max_digits=12, decimal_places=3)
    total_loss_cost: Decimal = Field(..., max_digits=14, decimal_places=2)


class WastageReportResponse(BaseModel):
    """Phản hồi API `GET /api/v1/reports/wastage`."""

    from_date: date
    to_date: date
    summary: WastageSummaryMetrics
    by_date: List[WastageByDateItem] = Field(default_factory=list)
    by_product: List[WastageByProductItem] = Field(default_factory=list)
    # Tương thích trực tiếp với giao diện Angular `/reports`
    total_loss_cost: Decimal = Field(
        default=Decimal("0.00"), max_digits=14, decimal_places=2
    )
    items: List[WastageByProductItem] = Field(default_factory=list)


# =============================================================================
# 5. DASHBOARD KPIS TỔNG HỢP (FR-F05, NFR-P05)
# =============================================================================
class DashboardKpiMetrics(BaseModel):
    """Bộ chỉ số KPI trên Dashboard (ẩn doanh thu khi role là WAREHOUSE)."""

    today_revenue: Optional[Decimal] = Field(
        default=None, max_digits=14, decimal_places=2
    )
    today_orders: Optional[int] = None
    avg_order_value: Optional[Decimal] = Field(
        default=None, max_digits=14, decimal_places=2
    )
    low_stock_count: int = 0
    expiring_soon_count: int = 0
    today_wastage_cost: Decimal = Field(
        default=Decimal("0.00"), max_digits=14, decimal_places=2
    )


class DashboardRevenuePoint(BaseModel):
    """Điểm dữ liệu biểu đồ doanh thu 7 ngày gần nhất."""

    report_date: date
    label: str
    net_revenue: Decimal = Field(..., max_digits=14, decimal_places=2)
    total_orders: int = 0


class DashboardExpiringAlertItem(BaseModel):
    """Cảnh báo mặt hàng có số lượng sắp hết hạn từ Read-Model."""

    product_id: UUID
    product_name: str
    expiring_soon_qty: Decimal = Field(..., max_digits=10, decimal_places=3)
    snapshot_date: date


class DashboardLowStockAlertItem(BaseModel):
    """Cảnh báo mặt hàng tồn khả dụng thấp cho giao diện Dashboard."""

    product_id: UUID
    product_name: str
    available_quantity: Decimal = Field(..., max_digits=10, decimal_places=3)
    unit: str = "kg"


class DashboardResponse(BaseModel):
    """Phản hồi API `GET /api/v1/reports/dashboard`."""

    as_of_date: date
    has_data: bool
    kpis: DashboardKpiMetrics
    revenue_7d: List[DashboardRevenuePoint] = Field(default_factory=list)
    top_products_7d: List[TopProductItem] = Field(default_factory=list)
    expiring_soon_alerts: List[DashboardExpiringAlertItem] = Field(default_factory=list)
    sync_checkpoints: List[SyncCheckpointItem] = Field(default_factory=list)
    # Tương thích trực tiếp với giao diện Angular `/dashboard`
    today_revenue: Optional[Decimal] = Field(
        default=None, max_digits=14, decimal_places=2
    )
    new_orders: int = 0
    revenue_last_7_days: List[DailyRevenueItem] = Field(default_factory=list)
    low_stock_alerts: List[DashboardLowStockAlertItem] = Field(default_factory=list)
    expiring_lots: List[ExpiringLotItem] = Field(default_factory=list)
