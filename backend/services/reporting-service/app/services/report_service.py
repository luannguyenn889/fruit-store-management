"""
Module: app.services.report_service (Reporting Service)
Nhiệm vụ: Xử lý nghiệp vụ tổng hợp số liệu từ Read-Model cho 5 nhóm API Báo cáo
          & Dashboard của Thành viên 3 (FR-F01..FR-F05, NFR-P05, FR-H01):
          - Chuẩn hóa ngày báo cáo theo múi giờ `Asia/Ho_Chi_Minh` (`UTC+7`).
          - Tính toán bằng `Decimal` (không dùng `float`).
          - Che dữ liệu doanh thu/tài chính trên Dashboard khi người gọi là `WAREHOUSE`.
"""

from datetime import date, datetime, timedelta, timezone, tzinfo
from decimal import Decimal, ROUND_HALF_UP
import logging
from typing import Any, Dict, List, Optional, Tuple
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.deps import Actor
from app.core.exceptions import AppError
from app.repositories.report_repository import ReportRepository
from app.schemas.report import (
    DailyRevenueItem,
    DashboardExpiringAlertItem,
    DashboardKpiMetrics,
    DashboardLowStockAlertItem,
    DashboardResponse,
    DashboardRevenuePoint,
    ExpiringLotItem,
    InventorySnapshotItem,
    InventorySummaryResponse,
    RevenueBucketItem,
    RevenuePeriodLiteral,
    RevenueReportResponse,
    RevenueSummaryMetrics,
    TopProductItem,
    TopProductSortLiteral,
    TopProductsResponse,
    WastageByDateItem,
    WastageByProductItem,
    WastageReportResponse,
    WastageSummaryMetrics,
)
from app.schemas.sync import SyncCheckpointItem

logger = logging.getLogger("reporting-service.reports")

ZERO_MONEY = Decimal("0.00")
ZERO_QTY = Decimal("0.000")
LOW_STOCK_THRESHOLD = Decimal("10.000")
SYSTEM_ACTOR_ID = "00000000-0000-0000-0000-000000000001"


def _resolve_timezone(tz_name: str) -> tzinfo:
    """Lấy đối tượng múi giờ `Asia/Ho_Chi_Minh` (fallback UTC+7 trên Windows thiếu tzdata)."""
    try:
        return ZoneInfo(tz_name)
    except ZoneInfoNotFoundError:
        return timezone(timedelta(hours=7), name=tz_name)


def _q2(value: Decimal) -> Decimal:
    """Làm tròn số tiền VNĐ 2 chữ số thập phân."""
    return Decimal(value).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _q3(value: Decimal) -> Decimal:
    """Làm tròn khối lượng/số lượng 3 chữ số thập phân."""
    return Decimal(value).quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)


class ReportService:
    """Dịch vụ tổng hợp báo cáo quản trị từ Read-Model `fruitstore_reporting_db`."""

    def __init__(
        self,
        session: AsyncSession,
        http_client: Optional[httpx.AsyncClient] = None,
    ) -> None:
        self.session = session
        self.repo = ReportRepository(session)
        self.tz = _resolve_timezone(settings.TIMEZONE)
        self._http_client = http_client

    def _today_local(self) -> date:
        """Lấy ngày hiện tại theo múi giờ `Asia/Ho_Chi_Minh`."""
        return datetime.now(self.tz).date()

    def _resolve_date_range(
        self,
        from_date: Optional[date],
        to_date: Optional[date],
        default_days: int = 30,
    ) -> Tuple[date, date]:
        """Chuẩn hóa khoảng ngày lọc báo cáo và kiểm tra `from_date <= to_date`."""
        resolved_to = to_date or self._today_local()
        resolved_from = from_date or (resolved_to - timedelta(days=default_days - 1))
        if resolved_from > resolved_to:
            raise AppError(
                status_code=400,
                code="INVALID_DATE_RANGE",
                message="Ngày bắt đầu không được lớn hơn ngày kết thúc.",
                details={
                    "from_date": resolved_from.isoformat(),
                    "to_date": resolved_to.isoformat(),
                },
            )
        return resolved_from, resolved_to

    @staticmethod
    def _bucket_key_and_label(report_date: date, period: RevenuePeriodLiteral) -> Tuple[str, str]:
        """Xác định khóa gom nhóm và nhãn hiển thị theo kỳ ngày/tuần/tháng."""
        if period == "week":
            week_start = report_date - timedelta(days=report_date.weekday())
            return (
                week_start.isoformat(),
                f"Tuần {week_start.strftime('%d/%m/%Y')}",
            )
        if period == "month":
            return (
                report_date.strftime("%Y-%m"),
                report_date.strftime("%m/%Y"),
            )
        return (
            report_date.isoformat(),
            report_date.strftime("%d/%m/%Y"),
        )

    # =========================================================================
    # 1. BÁO CÁO DOANH THU NGÀY / TUẦN / THÁNG (FR-F01)
    # =========================================================================
    async def get_revenue_report(
        self,
        *,
        period: RevenuePeriodLiteral = "day",
        from_date: Optional[date] = None,
        to_date: Optional[date] = None,
    ) -> RevenueReportResponse:
        """Tổng hợp doanh thu và đơn hàng theo kỳ `day`, `week` hoặc `month`."""
        start_d, end_d = self._resolve_date_range(from_date, to_date, default_days=30)
        rows = await self.repo.list_daily_sales(start_d, end_d)

        total_orders = 0
        pos_orders = 0
        online_orders = 0
        cancelled_orders = 0
        gross_revenue = ZERO_MONEY
        discount_total = ZERO_MONEY
        net_revenue = ZERO_MONEY

        buckets: Dict[str, Dict[str, Any]] = {}
        daily_items: List[DailyRevenueItem] = []

        for row in rows:
            total_orders += row.total_orders
            pos_orders += row.pos_orders
            online_orders += row.online_orders
            cancelled_orders += row.cancelled_orders
            gross_revenue += row.gross_revenue
            discount_total += row.discount_total
            net_revenue += row.net_revenue

            daily_items.append(DailyRevenueItem.model_validate(row))

            b_key, b_label = self._bucket_key_and_label(row.report_date, period)
            b_acc = buckets.setdefault(
                b_key,
                {
                    "bucket": b_key,
                    "label": b_label,
                    "total_orders": 0,
                    "pos_orders": 0,
                    "online_orders": 0,
                    "cancelled_orders": 0,
                    "gross_revenue": ZERO_MONEY,
                    "discount_total": ZERO_MONEY,
                    "net_revenue": ZERO_MONEY,
                },
            )
            b_acc["total_orders"] += row.total_orders
            b_acc["pos_orders"] += row.pos_orders
            b_acc["online_orders"] += row.online_orders
            b_acc["cancelled_orders"] += row.cancelled_orders
            b_acc["gross_revenue"] += row.gross_revenue
            b_acc["discount_total"] += row.discount_total
            b_acc["net_revenue"] += row.net_revenue

        summary = RevenueSummaryMetrics(
            total_orders=total_orders,
            pos_orders=pos_orders,
            online_orders=online_orders,
            cancelled_orders=cancelled_orders,
            gross_revenue=_q2(gross_revenue),
            discount_total=_q2(discount_total),
            net_revenue=_q2(net_revenue),
        )
        series = [
            RevenueBucketItem(
                bucket=item["bucket"],
                label=item["label"],
                total_orders=item["total_orders"],
                pos_orders=item["pos_orders"],
                online_orders=item["online_orders"],
                cancelled_orders=item["cancelled_orders"],
                gross_revenue=_q2(item["gross_revenue"]),
                discount_total=_q2(item["discount_total"]),
                net_revenue=_q2(item["net_revenue"]),
            )
            for item in buckets.values()
        ]

        return RevenueReportResponse(
            period=period,
            from_date=start_d,
            to_date=end_d,
            summary=summary,
            series=series,
            total_orders=summary.total_orders,
            pos_orders=summary.pos_orders,
            online_orders=summary.online_orders,
            cancelled_orders=summary.cancelled_orders,
            gross_revenue=summary.gross_revenue,
            discount_total=summary.discount_total,
            net_revenue=summary.net_revenue,
            daily=daily_items,
        )

    # =========================================================================
    # 2. TOP SẢN PHẨM BÁN CHẠY (FR-F02)
    # =========================================================================
    async def get_top_products(
        self,
        *,
        from_date: Optional[date] = None,
        to_date: Optional[date] = None,
        sort_by: TopProductSortLiteral = "revenue",
        limit: int = 10,
    ) -> TopProductsResponse:
        """Xếp hạng sản phẩm bán chạy theo doanh thu (`revenue`) hoặc sản lượng (`quantity`)."""
        start_d, end_d = self._resolve_date_range(from_date, to_date, default_days=30)
        rows = await self.repo.list_product_sales(start_d, end_d)

        grouped: Dict[UUID, Dict[str, Any]] = {}
        for row in rows:
            acc = grouped.setdefault(
                row.product_id,
                {
                    "product_id": row.product_id,
                    "product_sku": row.product_sku,
                    "product_name": row.product_name,
                    "unit": row.unit,
                    "quantity_sold": ZERO_QTY,
                    "revenue": ZERO_MONEY,
                    "estimated_cogs": ZERO_MONEY,
                },
            )
            acc["product_sku"] = row.product_sku or acc["product_sku"]
            acc["product_name"] = row.product_name or acc["product_name"]
            acc["unit"] = row.unit or acc["unit"]
            acc["quantity_sold"] += row.quantity_sold
            acc["revenue"] += row.revenue
            acc["estimated_cogs"] += row.estimated_cogs

        items = [
            TopProductItem(
                product_id=val["product_id"],
                product_sku=val["product_sku"],
                product_name=val["product_name"],
                unit=val["unit"],
                quantity_sold=_q3(val["quantity_sold"]),
                revenue=_q2(val["revenue"]),
                estimated_cogs=_q2(val["estimated_cogs"]),
                gross_profit=_q2(val["revenue"] - val["estimated_cogs"]),
            )
            for val in grouped.values()
        ]

        if sort_by == "quantity":
            items.sort(key=lambda x: (x.quantity_sold, x.revenue), reverse=True)
        else:
            items.sort(key=lambda x: (x.revenue, x.quantity_sold), reverse=True)

        sliced = items[:limit]
        return TopProductsResponse(
            from_date=start_d,
            to_date=end_d,
            sort_by=sort_by,
            total=len(sliced),
            items=sliced,
        )

    # =========================================================================
    # 3. TỔNG HỢP TỒN KHO & LÔ SẮP HẾT HẠN (FR-F03)
    # =========================================================================
    async def _fetch_live_expiring_lots(
        self,
        expiring_days: int,
        product_names: Dict[UUID, str],
    ) -> List[ExpiringLotItem]:
        """
        Tùy chọn lấy chi tiết lô sắp hết hạn từ Inventory Service với timeout ngắn.
        Nếu Inventory Service không phản hồi hoặc đang chạy test cô lập, trả `[]` an toàn.
        """
        if self._http_client is None:
            return []

        url = (
            f"{settings.INVENTORY_SERVICE_URL.rstrip('/')}"
            f"{settings.API_V1_STR}/inventory/lots/expiring"
        )
        headers = {
            "X-Internal-Key": settings.INTERNAL_API_KEY,
            "X-User-Id": SYSTEM_ACTOR_ID,
            "X-User-Role": "ADMIN",
        }
        try:
            resp = await self._http_client.get(
                url, params={"days": expiring_days}, headers=headers
            )
            if resp.status_code != 200:
                return []
            body = resp.json()
            raw_lots = body.get("near_expiry_lots", [])
            lots: List[ExpiringLotItem] = []
            for lot in raw_lots:
                pid = UUID(str(lot["product_id"]))
                lots.append(
                    ExpiringLotItem(
                        lot_id=UUID(str(lot["id"])),
                        lot_code=str(lot["lot_code"]),
                        product_id=pid,
                        product_name=product_names.get(pid, f"Sản phẩm {str(pid)[:8]}"),
                        expiry_date=date.fromisoformat(str(lot["expiry_date"])),
                        days_remaining=int(lot.get("days_until_expiry", 0)),
                        remaining_quantity=_q3(
                            Decimal(str(lot.get("quantity_remaining", "0")))
                        ),
                        unit="kg",
                        unit_cost=_q2(Decimal(str(lot.get("unit_cost", "0")))),
                    )
                )
            return lots
        except Exception as exc:
            logger.debug("Bỏ qua truy vấn chi tiết lô sắp hết hạn trực tiếp: %s", exc)
            return []

    async def get_inventory_summary(
        self, *, expiring_days: int = 3
    ) -> InventorySummaryResponse:
        """Tổng hợp số lượng tồn kho, giá trị tồn và cảnh báo sắp hết hạn từ Read-Model."""
        snapshot_date = await self.repo.get_latest_snapshot_date() or self._today_local()
        snapshots = await self.repo.list_inventory_snapshots_by_date(snapshot_date)

        total_remaining = ZERO_QTY
        total_reserved = ZERO_QTY
        total_available = ZERO_QTY
        total_value = ZERO_MONEY
        expiring_qty = ZERO_QTY
        expiring_products_count = 0

        items: List[InventorySnapshotItem] = []
        product_names: Dict[UUID, str] = {}

        for snap in snapshots:
            product_names[snap.product_id] = snap.product_name
            avail = max(ZERO_QTY, snap.total_remaining - snap.total_reserved)
            total_remaining += snap.total_remaining
            total_reserved += snap.total_reserved
            total_available += avail
            total_value += snap.inventory_value
            expiring_qty += snap.expiring_soon_qty
            if snap.expiring_soon_qty > ZERO_QTY:
                expiring_products_count += 1

            items.append(
                InventorySnapshotItem(
                    product_id=snap.product_id,
                    product_name=snap.product_name,
                    total_remaining=_q3(snap.total_remaining),
                    total_reserved=_q3(snap.total_reserved),
                    available_qty=_q3(avail),
                    expiring_soon_qty=_q3(snap.expiring_soon_qty),
                    inventory_value=_q2(snap.inventory_value),
                )
            )

        live_lots = await self._fetch_live_expiring_lots(expiring_days, product_names)
        expiring_count = len(live_lots) if live_lots else expiring_products_count
        rounded_value = _q2(total_value)

        return InventorySummaryResponse(
            snapshot_date=snapshot_date,
            expiring_days=expiring_days,
            total_products=len(items),
            total_remaining=_q3(total_remaining),
            total_reserved=_q3(total_reserved),
            total_available=_q3(total_available),
            total_inventory_value=rounded_value,
            inventory_value=rounded_value,
            expiring_soon_qty=_q3(expiring_qty),
            expiring_soon_count=expiring_count,
            items=items,
            expiring_soon_lots=live_lots,
        )

    # =========================================================================
    # 4. CHI TIẾT HAO HỤT & HỦY HÀNG (FR-F04)
    # =========================================================================
    async def get_wastage_report(
        self,
        *,
        from_date: Optional[date] = None,
        to_date: Optional[date] = None,
    ) -> WastageReportResponse:
        """Thống kê hao hụt phân loại theo hết hạn (`expired`) và hư hỏng (`damaged`)."""
        start_d, end_d = self._resolve_date_range(from_date, to_date, default_days=30)
        rows = await self.repo.list_wastage(start_d, end_d)

        total_expired = ZERO_QTY
        total_damaged = ZERO_QTY
        total_loss = ZERO_MONEY

        date_map: Dict[date, Dict[str, Decimal]] = {}
        prod_map: Dict[UUID, Dict[str, Any]] = {}

        for row in rows:
            total_expired += row.expired_quantity
            total_damaged += row.damaged_quantity
            total_loss += row.total_loss_cost

            d_acc = date_map.setdefault(
                row.report_date,
                {
                    "expired_quantity": ZERO_QTY,
                    "damaged_quantity": ZERO_QTY,
                    "total_loss_cost": ZERO_MONEY,
                },
            )
            d_acc["expired_quantity"] += row.expired_quantity
            d_acc["damaged_quantity"] += row.damaged_quantity
            d_acc["total_loss_cost"] += row.total_loss_cost

            p_acc = prod_map.setdefault(
                row.product_id,
                {
                    "product_id": row.product_id,
                    "product_name": row.product_name,
                    "unit": row.unit,
                    "expired_quantity": ZERO_QTY,
                    "damaged_quantity": ZERO_QTY,
                    "total_loss_cost": ZERO_MONEY,
                },
            )
            p_acc["product_name"] = row.product_name or p_acc["product_name"]
            p_acc["unit"] = row.unit or p_acc["unit"]
            p_acc["expired_quantity"] += row.expired_quantity
            p_acc["damaged_quantity"] += row.damaged_quantity
            p_acc["total_loss_cost"] += row.total_loss_cost

        by_date = [
            WastageByDateItem(
                report_date=r_date,
                expired_quantity=_q3(vals["expired_quantity"]),
                damaged_quantity=_q3(vals["damaged_quantity"]),
                total_loss_cost=_q2(vals["total_loss_cost"]),
            )
            for r_date, vals in sorted(date_map.items(), key=lambda x: x[0])
        ]

        by_product = [
            WastageByProductItem(
                product_id=vals["product_id"],
                product_name=vals["product_name"],
                unit=vals["unit"],
                expired_quantity=_q3(vals["expired_quantity"]),
                damaged_quantity=_q3(vals["damaged_quantity"]),
                total_loss_cost=_q2(vals["total_loss_cost"]),
            )
            for vals in prod_map.values()
        ]
        by_product.sort(key=lambda x: x.total_loss_cost, reverse=True)

        rounded_loss = _q2(total_loss)
        summary = WastageSummaryMetrics(
            total_expired_quantity=_q3(total_expired),
            total_damaged_quantity=_q3(total_damaged),
            total_loss_cost=rounded_loss,
        )

        return WastageReportResponse(
            from_date=start_d,
            to_date=end_d,
            summary=summary,
            by_date=by_date,
            by_product=by_product,
            total_loss_cost=rounded_loss,
            items=by_product,
        )

    # =========================================================================
    # 5. DASHBOARD KPIS TỔNG HỢP (FR-F05, NFR-P05)
    # =========================================================================
    async def get_dashboard(self, *, actor: Actor) -> DashboardResponse:
        """
        Tổng hợp KPIs cho Dashboard trực tiếp từ Read-Model (đảm bảo phản hồi <= 2.0s).
        Nếu người dùng là `WAREHOUSE`, ẩn toàn bộ chỉ số doanh thu & top bán chạy.
        """
        today = self._today_local()
        start_7d = today - timedelta(days=6)
        can_view_finance = actor.role in ("MANAGER", "ADMIN")

        snapshot_date = await self.repo.get_latest_snapshot_date() or today
        snapshots = await self.repo.list_inventory_snapshots_by_date(snapshot_date)
        today_wastage_rows = await self.repo.list_wastage(today, today)
        checkpoints = await self.repo.list_sync_checkpoints()

        today_wastage_cost = _q2(
            sum((w.total_loss_cost for w in today_wastage_rows), ZERO_MONEY)
        )

        low_stock_alerts: List[DashboardLowStockAlertItem] = []
        expiring_alerts: List[DashboardExpiringAlertItem] = []
        synthetic_expiring_lots: List[ExpiringLotItem] = []

        for snap in snapshots:
            avail = max(ZERO_QTY, snap.total_remaining - snap.total_reserved)
            if avail < LOW_STOCK_THRESHOLD:
                low_stock_alerts.append(
                    DashboardLowStockAlertItem(
                        product_id=snap.product_id,
                        product_name=snap.product_name,
                        available_quantity=_q3(avail),
                        unit="kg",
                    )
                )
            if snap.expiring_soon_qty > ZERO_QTY:
                expiring_alerts.append(
                    DashboardExpiringAlertItem(
                        product_id=snap.product_id,
                        product_name=snap.product_name,
                        expiring_soon_qty=_q3(snap.expiring_soon_qty),
                        snapshot_date=snap.snapshot_date,
                    )
                )
                synthetic_expiring_lots.append(
                    ExpiringLotItem(
                        lot_id=snap.product_id,
                        lot_code="NEAR-EXPIRY",
                        product_id=snap.product_id,
                        product_name=snap.product_name,
                        expiry_date=snap.snapshot_date + timedelta(days=settings.EXPIRING_SOON_DAYS),
                        days_remaining=settings.EXPIRING_SOON_DAYS,
                        remaining_quantity=_q3(snap.expiring_soon_qty),
                        unit="kg",
                        unit_cost=ZERO_MONEY,
                    )
                )

        today_revenue: Optional[Decimal] = None
        today_orders: Optional[int] = None
        avg_order_value: Optional[Decimal] = None
        revenue_7d: List[DashboardRevenuePoint] = []
        daily_7d: List[DailyRevenueItem] = []
        top_products_7d: List[TopProductItem] = []
        sales_has_data = False

        if can_view_finance:
            sales_rows = await self.repo.list_daily_sales(start_7d, today)
            sales_by_date = {r.report_date: r for r in sales_rows}
            sales_has_data = len(sales_rows) > 0

            today_row = sales_by_date.get(today)
            today_rev_val = _q2(today_row.net_revenue) if today_row else ZERO_MONEY
            today_ord_val = today_row.total_orders if today_row else 0
            paid_ord_val = (
                max(0, today_row.total_orders - today_row.cancelled_orders)
                if today_row
                else 0
            )

            today_revenue = today_rev_val
            today_orders = today_ord_val
            avg_order_value = (
                _q2(today_rev_val / Decimal(paid_ord_val))
                if paid_ord_val > 0
                else ZERO_MONEY
            )

            if sales_has_data:
                for offset in range(7):
                    d = start_7d + timedelta(days=offset)
                    r = sales_by_date.get(d)
                    net_val = _q2(r.net_revenue) if r else ZERO_MONEY
                    ord_val = r.total_orders if r else 0
                    revenue_7d.append(
                        DashboardRevenuePoint(
                            report_date=d,
                            label=d.strftime("%d/%m"),
                            net_revenue=net_val,
                            total_orders=ord_val,
                        )
                    )
                    daily_7d.append(
                        DailyRevenueItem(
                            report_date=d,
                            total_orders=ord_val,
                            pos_orders=r.pos_orders if r else 0,
                            online_orders=r.online_orders if r else 0,
                            cancelled_orders=r.cancelled_orders if r else 0,
                            gross_revenue=_q2(r.gross_revenue) if r else ZERO_MONEY,
                            discount_total=_q2(r.discount_total) if r else ZERO_MONEY,
                            net_revenue=net_val,
                        )
                    )

            top_resp = await self.get_top_products(
                from_date=start_7d,
                to_date=today,
                sort_by="revenue",
                limit=5,
            )
            top_products_7d = top_resp.items

        has_data = bool(sales_has_data or snapshots or today_wastage_rows)
        kpis = DashboardKpiMetrics(
            today_revenue=today_revenue,
            today_orders=today_orders,
            avg_order_value=avg_order_value,
            low_stock_count=len(low_stock_alerts),
            expiring_soon_count=len(expiring_alerts),
            today_wastage_cost=today_wastage_cost,
        )

        return DashboardResponse(
            as_of_date=today,
            has_data=has_data,
            kpis=kpis,
            revenue_7d=revenue_7d,
            top_products_7d=top_products_7d,
            expiring_soon_alerts=expiring_alerts,
            sync_checkpoints=[
                SyncCheckpointItem.model_validate(c) for c in checkpoints
            ],
            today_revenue=today_revenue,
            new_orders=today_orders or 0,
            revenue_last_7_days=daily_7d,
            low_stock_alerts=low_stock_alerts,
            expiring_lots=synthetic_expiring_lots,
        )
