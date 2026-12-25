"""
Module: app.services.sync_service (Reporting Service)
Nhiệm vụ: Triển khai Scheduler S9 & Worker đồng bộ Read-Model (FR-C13, FR-D09, FR-F06, NFR-R04, AC-11):
          - Gọi định kỳ API dọn Reservation quá hạn TTL 15 phút bên Inventory Service.
          - Gọi định kỳ API hủy đơn PENDING_PAYMENT quá hạn TTL 15 phút bên Order Service.
          - Đồng bộ dữ liệu từ Catalog, Inventory, Order, Payment qua HTTP REST (không JOIN DB)
            và upsert idempotent vào 5 bảng Read-Model theo múi giờ `Asia/Ho_Chi_Minh`.
"""

from collections import defaultdict
from datetime import date, datetime, timedelta, timezone, tzinfo
from decimal import Decimal
import logging
from typing import Any, Dict, List, Optional, Tuple
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.repositories.sync_repository import SyncRepository
from app.schemas.sync import SyncCheckpointItem, SyncStatusResponse, SyncTriggerResponse

logger = logging.getLogger("reporting-service.sync")

SYSTEM_ACTOR_ID = "00000000-0000-0000-0000-000000000001"
PAID_ORDER_STATUSES = {"PAID", "PROCESSING", "SHIPPING", "COMPLETED"}
CANCELLED_ORDER_STATUSES = {"CANCELLED", "EXPIRED"}


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _resolve_timezone(tz_name: str) -> tzinfo:
    try:
        return ZoneInfo(tz_name)
    except ZoneInfoNotFoundError:
        return timezone(timedelta(hours=7), name=tz_name)


def _to_local_date(raw_dt: Any, tz: tzinfo) -> date:
    if isinstance(raw_dt, datetime):
        dt = raw_dt
    elif isinstance(raw_dt, str):
        dt = datetime.fromisoformat(raw_dt.replace("Z", "+00:00"))
    else:
        return datetime.now(tz).date()

    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(tz).date()


def _q2(val: Decimal) -> Decimal:
    return val.quantize(Decimal("0.01"))


def _q3(val: Decimal) -> Decimal:
    return val.quantize(Decimal("0.001"))


class SourceServiceClient:
    """Client HTTP REST nội bộ giao tiếp với các microservice nguồn (SOA)."""

    def __init__(self, timeout_seconds: float = 5.0) -> None:
        self.timeout_seconds = timeout_seconds

    def _headers(self, request_id: Optional[str] = None) -> Dict[str, str]:
        headers = {
            "X-Internal-Key": settings.INTERNAL_API_KEY,
            "X-User-Id": SYSTEM_ACTOR_ID,
            "X-User-Role": "ADMIN",
        }
        if request_id:
            headers["X-Request-ID"] = request_id
        return headers

    async def _fetch_paginated(
        self,
        url: str,
        *,
        limit_param: str = "limit",
        page_size: int = 100,
        request_id: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        items: List[Dict[str, Any]] = []
        page = 1
        async with httpx.AsyncClient(timeout=self.timeout_seconds) as client:
            while True:
                resp = await client.get(
                    url,
                    params={"page": page, limit_param: page_size},
                    headers=self._headers(request_id),
                )
                resp.raise_for_status()
                body = resp.json()
                batch = body.get("items", [])
                items.extend(batch)
                pages = int(body.get("pages") or 1)
                if page >= pages or not batch:
                    break
                page += 1
        return items

    async def expire_overdue_reservations(
        self, request_id: Optional[str] = None
    ) -> Dict[str, Any]:
        url = f"{settings.INVENTORY_SERVICE_URL.rstrip('/')}/api/v1/inventory/reservations/expire-overdue"
        async with httpx.AsyncClient(timeout=self.timeout_seconds) as client:
            resp = await client.post(url, headers=self._headers(request_id))
            resp.raise_for_status()
            return resp.json()

    async def expire_overdue_orders(
        self, request_id: Optional[str] = None
    ) -> Dict[str, Any]:
        url = f"{settings.ORDER_SERVICE_URL.rstrip('/')}/api/v1/orders/expire-overdue"
        async with httpx.AsyncClient(timeout=self.timeout_seconds) as client:
            resp = await client.post(url, headers=self._headers(request_id))
            resp.raise_for_status()
            return resp.json()

    async def fetch_catalog_products(
        self, request_id: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        url = f"{settings.CATALOG_SERVICE_URL.rstrip('/')}/api/v1/catalog/products"
        return await self._fetch_paginated(
            url, limit_param="size", page_size=100, request_id=request_id
        )

    async def fetch_inventory_lots(
        self, request_id: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        url = f"{settings.INVENTORY_SERVICE_URL.rstrip('/')}/api/v1/inventory/lots"
        return await self._fetch_paginated(
            url, limit_param="limit", page_size=100, request_id=request_id
        )

    async def fetch_inventory_movements(
        self, request_id: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        url = f"{settings.INVENTORY_SERVICE_URL.rstrip('/')}/api/v1/inventory/movements"
        return await self._fetch_paginated(
            url, limit_param="limit", page_size=100, request_id=request_id
        )

    async def fetch_orders(
        self, request_id: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        url = f"{settings.ORDER_SERVICE_URL.rstrip('/')}/api/v1/orders"
        return await self._fetch_paginated(
            url, limit_param="limit", page_size=100, request_id=request_id
        )

    async def fetch_order_detail(
        self, order_id: str, request_id: Optional[str] = None
    ) -> Dict[str, Any]:
        url = f"{settings.ORDER_SERVICE_URL.rstrip('/')}/api/v1/orders/{order_id}"
        async with httpx.AsyncClient(timeout=self.timeout_seconds) as client:
            resp = await client.get(url, headers=self._headers(request_id))
            resp.raise_for_status()
            return resp.json()

    async def fetch_payments(
        self, request_id: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        url = f"{settings.PAYMENT_SERVICE_URL.rstrip('/')}/api/v1/payments"
        return await self._fetch_paginated(
            url, limit_param="limit", page_size=100, request_id=request_id
        )


class SyncService:
    """Lớp điều phối Scheduler S9 và đồng bộ Read-Model vào `fruitstore_reporting_db`."""

    def __init__(
        self,
        session: AsyncSession,
        source_client: Optional[SourceServiceClient] = None,
    ) -> None:
        self.session = session
        self.repo = SyncRepository(session)
        self.client = source_client or SourceServiceClient()
        self.tz = _resolve_timezone(settings.TIMEZONE)

    async def run_ttl_cleanup(self, request_id: Optional[str] = None) -> Dict[str, Any]:
        """Thực thi dọn dẹp Reservation quá hạn (FR-C13) và Đơn quá hạn (FR-D09)."""
        summary: Dict[str, Any] = {"reservations": None, "orders": None, "errors": []}

        try:
            summary["reservations"] = await self.client.expire_overdue_reservations(
                request_id=request_id
            )
        except Exception as exc:
            logger.warning("Scheduler S9 FR-C13 (Inventory TTL) lỗi tạm thời: %s", exc)
            summary["errors"].append(f"inventory: {exc}")

        try:
            summary["orders"] = await self.client.expire_overdue_orders(
                request_id=request_id
            )
        except Exception as exc:
            logger.warning("Scheduler S9 FR-D09 (Order TTL) lỗi tạm thời: %s", exc)
            summary["errors"].append(f"order: {exc}")

        return summary

    async def sync_all_read_models(
        self, request_id: Optional[str] = None
    ) -> SyncTriggerResponse:
        """
        Đồng bộ dữ liệu từ Catalog, Inventory, Order, Payment sang Read-Model (FR-F06).
        Lỗi ở bất kỳ service nguồn nào được ghi vào `sync_checkpoints` nhưng không làm sập luồng.
        """
        now = _utc_now()
        today_local = datetime.now(self.tz).date()
        processed_dates: set[date] = set()
        has_failures = False

        catalog_map: Dict[str, Dict[str, Any]] = {}
        try:
            products = await self.client.fetch_catalog_products(request_id=request_id)
            catalog_map = {str(p["id"]): p for p in products}
            await self.repo.upsert_checkpoint(
                source_service="catalog-service",
                status="SUCCESS",
                last_error=None,
                synced_at=now,
            )
        except Exception as exc:
            has_failures = True
            logger.warning("Sync catalog-service thất bại: %s", exc)
            await self.repo.upsert_checkpoint(
                source_service="catalog-service",
                status="FAILED",
                last_error=str(exc)[:500],
                synced_at=now,
            )

        avg_cost_by_product: Dict[str, Decimal] = {}
        try:
            lots = await self.client.fetch_inventory_lots(request_id=request_id)
            movements = await self.client.fetch_inventory_movements(
                request_id=request_id
            )
            inv_dates, avg_cost_by_product = await self._sync_inventory_and_wastage(
                lots=lots,
                movements=movements,
                catalog_map=catalog_map,
                snapshot_date=today_local,
                synced_at=now,
            )
            processed_dates.update(inv_dates)
            await self.repo.upsert_checkpoint(
                source_service="inventory-service",
                status="SUCCESS",
                last_error=None,
                synced_at=now,
            )
        except Exception as exc:
            has_failures = True
            logger.warning("Sync inventory-service thất bại: %s", exc)
            await self.repo.upsert_checkpoint(
                source_service="inventory-service",
                status="FAILED",
                last_error=str(exc)[:500],
                synced_at=now,
            )

        payments_by_order: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
        try:
            payments = await self.client.fetch_payments(request_id=request_id)
            for p in payments:
                payments_by_order[str(p["order_id"])].append(p)
            await self.repo.upsert_checkpoint(
                source_service="payment-service",
                status="SUCCESS",
                last_error=None,
                synced_at=now,
            )
        except Exception as exc:
            has_failures = True
            logger.warning("Sync payment-service thất bại: %s", exc)
            await self.repo.upsert_checkpoint(
                source_service="payment-service",
                status="FAILED",
                last_error=str(exc)[:500],
                synced_at=now,
            )

        try:
            orders = await self.client.fetch_orders(request_id=request_id)
            order_dates = await self._sync_orders_and_products(
                orders=orders,
                payments_by_order=payments_by_order,
                avg_cost_by_product=avg_cost_by_product,
                synced_at=now,
                request_id=request_id,
            )
            processed_dates.update(order_dates)
            await self.repo.upsert_checkpoint(
                source_service="order-service",
                status="SUCCESS",
                last_error=None,
                synced_at=now,
            )
        except Exception as exc:
            has_failures = True
            logger.warning("Sync order-service thất bại: %s", exc)
            await self.repo.upsert_checkpoint(
                source_service="order-service",
                status="FAILED",
                last_error=str(exc)[:500],
                synced_at=now,
            )

        await self.session.commit()
        checkpoints = await self.repo.list_checkpoints()
        return SyncTriggerResponse(
            status="PARTIAL_FAILURE" if has_failures else "SUCCESS",
            synced_at=now,
            days_processed=len(processed_dates),
            checkpoints=[SyncCheckpointItem.model_validate(c) for c in checkpoints],
        )

    async def _sync_inventory_and_wastage(
        self,
        *,
        lots: List[Dict[str, Any]],
        movements: List[Dict[str, Any]],
        catalog_map: Dict[str, Dict[str, Any]],
        snapshot_date: date,
        synced_at: datetime,
    ) -> Tuple[set[date], Dict[str, Decimal]]:
        dates_touched: set[date] = set()
        lot_by_id: Dict[str, Dict[str, Any]] = {}

        inv_agg: Dict[str, Dict[str, Any]] = {}
        cost_acc: Dict[str, List[Decimal]] = defaultdict(list)

        for lot in lots:
            lot_by_id[str(lot["id"])] = lot
            pid_str = str(lot["product_id"])
            prod_info = catalog_map.get(pid_str, {})
            prod_name = prod_info.get("name") or f"Sản phẩm {pid_str[:8]}"

            remaining = Decimal(str(lot.get("quantity_remaining", "0")))
            reserved = Decimal(str(lot.get("quantity_reserved", "0")))
            unit_cost = Decimal(str(lot.get("unit_cost", "0")))
            cost_acc[pid_str].append(unit_cost)

            days_until = int(lot.get("days_until_expiry", 999))
            is_expired = bool(lot.get("is_expired", False))
            expiring_qty = (
                remaining
                if (not is_expired and 0 <= days_until <= settings.EXPIRING_SOON_DAYS)
                or lot.get("status") == "NEAR_EXPIRY"
                else Decimal("0")
            )

            bucket = inv_agg.setdefault(
                pid_str,
                {
                    "snapshot_date": snapshot_date,
                    "product_id": UUID(pid_str),
                    "product_name": prod_name,
                    "total_remaining": Decimal("0"),
                    "total_reserved": Decimal("0"),
                    "expiring_soon_qty": Decimal("0"),
                    "inventory_value": Decimal("0"),
                },
            )
            bucket["total_remaining"] += remaining
            bucket["total_reserved"] += reserved
            bucket["expiring_soon_qty"] += expiring_qty
            bucket["inventory_value"] += remaining * unit_cost

        snapshot_rows = []
        for row in inv_agg.values():
            snapshot_rows.append(
                {
                    "snapshot_date": row["snapshot_date"],
                    "product_id": row["product_id"],
                    "product_name": row["product_name"],
                    "total_remaining": _q3(row["total_remaining"]),
                    "total_reserved": _q3(row["total_reserved"]),
                    "expiring_soon_qty": _q3(row["expiring_soon_qty"]),
                    "inventory_value": _q2(row["inventory_value"]),
                }
            )
        if snapshot_rows:
            await self.repo.upsert_inventory_snapshots(snapshot_rows)
            dates_touched.add(snapshot_date)

        wastage_agg: Dict[Tuple[date, str], Dict[str, Any]] = {}
        for mv in movements:
            mv_type = mv.get("movement_type")
            if mv_type not in ("WASTE_EXPIRED", "WASTE_DAMAGED"):
                continue
            lot = lot_by_id.get(str(mv.get("lot_id")))
            if not lot:
                continue

            pid_str = str(lot["product_id"])
            prod_info = catalog_map.get(pid_str, {})
            prod_name = prod_info.get("name") or f"Sản phẩm {pid_str[:8]}"
            unit = prod_info.get("unit") or "kg"

            r_date = _to_local_date(mv.get("created_at"), self.tz)
            qty = abs(Decimal(str(mv.get("quantity_change", "0"))))
            unit_cost = Decimal(str(mv.get("unit_cost_snapshot", "0")))
            loss_cost = qty * unit_cost

            key = (r_date, pid_str)
            bucket = wastage_agg.setdefault(
                key,
                {
                    "report_date": r_date,
                    "product_id": UUID(pid_str),
                    "product_name": prod_name,
                    "unit": unit,
                    "expired_quantity": Decimal("0"),
                    "damaged_quantity": Decimal("0"),
                    "total_loss_cost": Decimal("0"),
                    "updated_at": synced_at,
                },
            )
            if mv_type == "WASTE_EXPIRED":
                bucket["expired_quantity"] += qty
            else:
                bucket["damaged_quantity"] += qty
            bucket["total_loss_cost"] += loss_cost

        wastage_rows = []
        for row in wastage_agg.values():
            dates_touched.add(row["report_date"])
            wastage_rows.append(
                {
                    **row,
                    "expired_quantity": _q3(row["expired_quantity"]),
                    "damaged_quantity": _q3(row["damaged_quantity"]),
                    "total_loss_cost": _q2(row["total_loss_cost"]),
                }
            )
        await self.repo.upsert_wastage_summary(wastage_rows)

        # Đồng bộ InboundSummary từ movement IN
        inbound_agg: Dict[Tuple[date, str], Dict[str, Any]] = {}
        for mv in movements:
            if mv.get("movement_type") != "IN":
                continue
            lot = lot_by_id.get(str(mv.get("lot_id")))
            if not lot:
                continue
            pid_str = str(lot["product_id"])
            r_date = _to_local_date(mv.get("created_at"), self.tz)
            qty = abs(Decimal(str(mv.get("quantity_change", "0"))))
            sup_raw = lot.get("supplier_id")
            sup_uuid = UUID(str(sup_raw)) if sup_raw else None
            key = (r_date, pid_str)
            bucket = inbound_agg.setdefault(
                key,
                {
                    "report_date": r_date,
                    "product_id": UUID(pid_str),
                    "supplier_id": sup_uuid,
                    "received_quantity": Decimal("0"),
                    "updated_at": synced_at,
                },
            )
            bucket["received_quantity"] += qty
            if sup_uuid is not None:
                bucket["supplier_id"] = sup_uuid

        inbound_rows = [
            {**row, "received_quantity": _q3(row["received_quantity"])}
            for row in inbound_agg.values()
        ]
        if inbound_rows:
            await self.repo.upsert_inbound_summary(inbound_rows)

        # Đồng bộ ProductDim từ catalog_map + lô nhập mới nhất
        latest_lot_by_product: Dict[str, Dict[str, Any]] = {}
        for lot in lots:
            pid_str = str(lot["product_id"])
            prev = latest_lot_by_product.get(pid_str)
            key_cur = (str(lot.get("received_date") or ""), str(lot.get("created_at") or ""))
            if prev is None:
                latest_lot_by_product[pid_str] = lot
            else:
                key_prev = (
                    str(prev.get("received_date") or ""),
                    str(prev.get("created_at") or ""),
                )
                if key_cur >= key_prev:
                    latest_lot_by_product[pid_str] = lot

        dim_rows: List[Dict[str, Any]] = []
        for pid_str, pdata in catalog_map.items():
            latest_lot = latest_lot_by_product.get(pid_str, {})
            sup_raw = latest_lot.get("supplier_id")
            cat_raw = pdata.get("category_id")
            price_val = Decimal(str(pdata.get("price") or "0"))
            eff_val = Decimal(str(pdata.get("effective_price") or price_val))
            dim_rows.append(
                {
                    "product_id": UUID(pid_str),
                    "category_id": UUID(str(cat_raw)) if cat_raw else None,
                    "sku": str(pdata.get("sku") or "")[:50],
                    "name": str(pdata.get("name") or f"Sản phẩm {pid_str[:8]}")[:200],
                    "unit": str(pdata.get("unit") or "kg")[:20],
                    "status": str(pdata.get("status") or "ACTIVE")[:25],
                    "price": _q2(price_val),
                    "effective_price": _q2(eff_val),
                    "is_on_sale": bool(pdata.get("is_on_sale", False)),
                    "sale_type": pdata.get("sale_type"),
                    "shelf_life_days": int(pdata.get("default_shelf_life_days") or 7),
                    "last_supplier_id": UUID(str(sup_raw)) if sup_raw else None,
                    "last_unit_cost": _q2(Decimal(str(latest_lot.get("unit_cost") or "0"))),
                    "updated_at": synced_at,
                }
            )
        if dim_rows:
            await self.repo.upsert_product_dims(dim_rows)

        avg_cost = {
            pid: (sum(costs) / Decimal(len(costs)))
            for pid, costs in cost_acc.items()
            if costs
        }
        return dates_touched, avg_cost

    async def _sync_orders_and_products(
        self,
        *,
        orders: List[Dict[str, Any]],
        payments_by_order: Dict[str, List[Dict[str, Any]]],
        avg_cost_by_product: Dict[str, Decimal],
        synced_at: datetime,
        request_id: Optional[str] = None,
    ) -> set[date]:
        dates_touched: set[date] = set()
        daily_agg: Dict[date, Dict[str, Any]] = {}
        product_agg: Dict[Tuple[date, str], Dict[str, Any]] = {}

        for order in orders:
            r_date = _to_local_date(order.get("created_at"), self.tz)
            dates_touched.add(r_date)
            daily = daily_agg.setdefault(
                r_date,
                {
                    "report_date": r_date,
                    "total_orders": 0,
                    "pos_orders": 0,
                    "online_orders": 0,
                    "cancelled_orders": 0,
                    "gross_revenue": Decimal("0"),
                    "discount_total": Decimal("0"),
                    "net_revenue": Decimal("0"),
                    "updated_at": synced_at,
                },
            )

            daily["total_orders"] += 1
            channel = str(order.get("channel") or "POS").upper()
            if channel == "POS":
                daily["pos_orders"] += 1
            elif channel == "ONLINE":
                daily["online_orders"] += 1

            status = str(order.get("status") or "").upper()
            payment_status = str(order.get("payment_status") or "").upper()
            if status in CANCELLED_ORDER_STATUSES:
                daily["cancelled_orders"] += 1

            is_paid_order = status not in CANCELLED_ORDER_STATUSES and (
                status in PAID_ORDER_STATUSES
                or payment_status in ("PAID", "REFUNDED")
            )
            if not is_paid_order:
                continue

            subtotal = Decimal(str(order.get("subtotal", "0")))
            discount = Decimal(str(order.get("discount_amount", "0")))
            total_amount = Decimal(str(order.get("total_amount", "0")))

            order_payments = payments_by_order.get(str(order["id"]), [])
            refunded_amount = Decimal("0")
            if payment_status == "REFUNDED":
                refunded_amount = total_amount
            elif any(p.get("status") == "REFUNDED" for p in order_payments):
                refunded_amount = total_amount

            daily["gross_revenue"] += subtotal
            daily["discount_total"] += discount
            net = max(Decimal("0"), total_amount - refunded_amount)
            daily["net_revenue"] += net

            if refunded_amount >= total_amount:
                continue

            detail = await self.client.fetch_order_detail(
                str(order["id"]), request_id=request_id
            )
            for item in detail.get("items", []):
                pid_str = str(item["product_id"])
                qty = Decimal(str(item.get("quantity", "0")))
                line_total = Decimal(str(item.get("line_total", "0")))
                unit_cost = avg_cost_by_product.get(pid_str, Decimal("0"))
                cogs = qty * unit_cost

                p_key = (r_date, pid_str)
                p_bucket = product_agg.setdefault(
                    p_key,
                    {
                        "report_date": r_date,
                        "product_id": UUID(pid_str),
                        "product_sku": str(item.get("product_sku_snapshot") or ""),
                        "product_name": str(item.get("product_name_snapshot") or ""),
                        "unit": str(item.get("unit_snapshot") or "kg"),
                        "quantity_sold": Decimal("0"),
                        "revenue": Decimal("0"),
                        "estimated_cogs": Decimal("0"),
                        "updated_at": synced_at,
                    },
                )
                p_bucket["quantity_sold"] += qty
                p_bucket["revenue"] += line_total
                p_bucket["estimated_cogs"] += cogs

        daily_rows = [
            {
                **row,
                "gross_revenue": _q2(row["gross_revenue"]),
                "discount_total": _q2(row["discount_total"]),
                "net_revenue": _q2(row["net_revenue"]),
            }
            for row in daily_agg.values()
        ]
        product_rows = [
            {
                **row,
                "quantity_sold": _q3(row["quantity_sold"]),
                "revenue": _q2(row["revenue"]),
                "estimated_cogs": _q2(row["estimated_cogs"]),
            }
            for row in product_agg.values()
        ]
        await self.repo.upsert_daily_sales(daily_rows)
        await self.repo.upsert_product_sales(product_rows)
        return dates_touched

    async def get_sync_status(self) -> SyncStatusResponse:
        checkpoints = await self.repo.list_checkpoints()
        return SyncStatusResponse(
            checkpoints=[SyncCheckpointItem.model_validate(c) for c in checkpoints]
        )
