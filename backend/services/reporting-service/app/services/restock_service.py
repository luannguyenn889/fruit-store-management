"""
Module: app.services.restock_service (Reporting Service)
Nhiệm vụ: Engine gợi ý số lượng hàng nhập & kích cầu cho hàng tươi sống (Task 7):
          - ADS có trọng số (7 ngày gần 0.6 + 7 ngày trước 0.4 khi đủ dữ liệu) + hệ số DOW [0.7, 1.5].
          - DOC (Days of Cover), Wastage Rate, trần chống thối hỏng (spoil_cap = ADS * shelf_life * 0.7).
          - Phân loại FAST / NORMAL / SLOW / NO_DATA và đề xuất hành động:
            REORDER, REDUCE_NEXT_PO, SPLIT_DELIVERY, REVIEW_SUPPLIER, MARK_OUT_OF_SEASON,
            EXPIRY_MARKDOWN (15%/30%/50% theo ngày còn lại), COMBO_SUGGEST, FLASH_SALE.
          - Lấy dữ liệu bổ sung live (PO DRAFT đang về, lead time NCC, ngày hết hạn lô)
            với timeout ngắn 3s; lỗi tự động fallback + gắn `warnings[]`.
          - Ẩn thông tin giá/chi phí khi vai trò là `WAREHOUSE`.
"""

from collections import defaultdict
from datetime import date, datetime, time, timedelta, timezone, tzinfo
from decimal import Decimal, ROUND_HALF_UP
import logging
from typing import Any, Dict, List, Optional, Tuple
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.deps import Actor
from app.repositories.report_repository import ReportRepository
from app.schemas.restock import (
    RestockActionItem,
    RestockSuggestionItem,
    RestockSuggestionsResponse,
    RestockSummaryMetrics,
)

logger = logging.getLogger("reporting-service.restock")

ZERO_QTY = Decimal("0.000")
ZERO_MONEY = Decimal("0.00")
ONE = Decimal("1")
SYSTEM_ACTOR_ID = "00000000-0000-0000-0000-000000000001"


def _resolve_tz(tz_name: str) -> tzinfo:
    try:
        return ZoneInfo(tz_name)
    except ZoneInfoNotFoundError:
        return timezone(timedelta(hours=7), name=tz_name)


def _q2(val: Decimal) -> Decimal:
    return Decimal(val).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _q3(val: Decimal) -> Decimal:
    return Decimal(val).quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)


def _round_by_unit(qty: Decimal, unit: str) -> Decimal:
    if qty <= ZERO_QTY:
        return ZERO_QTY
    if unit.lower() == "kg":
        # Làm tròn theo bội số 0.5 kg
        steps = (qty / Decimal("0.5")).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
        rounded = steps * Decimal("0.5")
        return _q3(rounded)
    rounded_int = qty.quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    return _q3(rounded_int)


class RestockService:
    """Dịch vụ tính toán gợi ý nhập hàng & kích cầu từ Read-Model + dữ liệu live Inventory."""

    def __init__(
        self,
        session: AsyncSession,
        http_client: Optional[httpx.AsyncClient] = None,
    ) -> None:
        self.session = session
        self.repo = ReportRepository(session)
        self.tz = _resolve_tz(settings.TIMEZONE)
        self._http_client = http_client

    def _inv_headers(self) -> Dict[str, str]:
        return {
            "X-Internal-Key": settings.INTERNAL_API_KEY,
            "X-User-Id": SYSTEM_ACTOR_ID,
            "X-User-Role": "ADMIN",
        }

    async def _get_json(
        self, url: str, params: Optional[Dict[str, Any]] = None
    ) -> Optional[Any]:
        try:
            if self._http_client is not None:
                resp = await self._http_client.get(
                    url, params=params, headers=self._inv_headers()
                )
            else:
                async with httpx.AsyncClient(timeout=3.0) as client:
                    resp = await client.get(
                        url, params=params, headers=self._inv_headers()
                    )
            if resp.status_code != 200:
                return None
            return resp.json()
        except Exception as exc:
            logger.debug("Live inventory lookup failed (%s): %s", url, exc)
            return None

    async def _fetch_live_context(
        self, warnings: List[str]
    ) -> Tuple[Dict[UUID, int], Dict[UUID, Decimal], Dict[UUID, Dict[str, Any]]]:
        inv_base = f"{settings.INVENTORY_SERVICE_URL.rstrip('/')}{settings.API_V1_STR}/inventory"

        min_days_map: Dict[UUID, int] = {}
        exp_data = await self._get_json(
            f"{inv_base}/lots/expiring", params={"days": settings.EXPIRING_SOON_DAYS}
        )
        if isinstance(exp_data, dict):
            for lot in exp_data.get("near_expiry_lots", []):
                try:
                    pid = UUID(str(lot["product_id"]))
                    days_left = int(lot.get("days_until_expiry", settings.EXPIRING_SOON_DAYS))
                    if pid not in min_days_map or days_left < min_days_map[pid]:
                        min_days_map[pid] = days_left
                except Exception:
                    continue
        else:
            warnings.append("Không lấy được chi tiết lô cận date live từ Inventory (dùng dữ liệu Read-Model).")

        incoming_po_map: Dict[UUID, Decimal] = defaultdict(lambda: ZERO_QTY)
        po_data = await self._get_json(
            f"{inv_base}/purchase-orders", params={"status": "DRAFT", "limit": 100}
        )
        if isinstance(po_data, dict):
            for po in po_data.get("items", []):
                for item in po.get("items", []):
                    try:
                        pid = UUID(str(item["product_id"]))
                        ordered = Decimal(str(item.get("quantity_ordered") or "0"))
                        received = Decimal(str(item.get("quantity_received") or "0"))
                        pending = max(ZERO_QTY, ordered - received)
                        incoming_po_map[pid] += pending
                    except Exception:
                        continue
        else:
            warnings.append("Không lấy được danh sách PO DRAFT live từ Inventory (tạm tính đang về = 0).")

        supplier_map: Dict[UUID, Dict[str, Any]] = {}
        sup_data = await self._get_json(f"{inv_base}/suppliers", params={"limit": 100})
        if isinstance(sup_data, dict):
            for sup in sup_data.get("items", []):
                try:
                    sid = UUID(str(sup["id"]))
                    supplier_map[sid] = sup
                except Exception:
                    continue
        else:
            warnings.append("Không lấy được cấu hình lead time NCC live từ Inventory (dùng mặc định).")

        return min_days_map, dict(incoming_po_map), supplier_map

    def _compute_weighted_ads_and_dow(
        self,
        daily_sales: Dict[date, Decimal],
        today: date,
        lookback_days: int,
        cover_days: int,
    ) -> Tuple[Decimal, Decimal, int]:
        start_d = today - timedelta(days=lookback_days - 1)
        active_days = sum(1 for v in daily_sales.values() if v > ZERO_QTY)
        if not daily_sales:
            return ZERO_QTY, ONE, 0

        if lookback_days >= 10:
            recent_start = today - timedelta(days=6)
            recent_sum = sum(
                (v for d, v in daily_sales.items() if recent_start <= d <= today),
                ZERO_QTY,
            )
            prior_days = max(1, lookback_days - 7)
            prior_sum = sum(
                (v for d, v in daily_sales.items() if start_d <= d < recent_start),
                ZERO_QTY,
            )
            recent_avg = recent_sum / Decimal(7)
            if prior_sum > ZERO_QTY:
                prior_avg = prior_sum / Decimal(prior_days)
                ads = recent_avg * Decimal("0.6") + prior_avg * Decimal("0.4")
            else:
                total_sum = recent_sum + prior_sum
                ads = total_sum / Decimal(lookback_days)
        else:
            total_sum = sum(daily_sales.values(), ZERO_QTY)
            ads = total_sum / Decimal(max(1, lookback_days))

        dow_factor = ONE
        if ads > ZERO_QTY and active_days >= 5:
            by_dow: Dict[int, List[Decimal]] = defaultdict(list)
            for offset in range(lookback_days):
                d = start_d + timedelta(days=offset)
                by_dow[d.weekday()].append(daily_sales.get(d, ZERO_QTY))
            future_factors: List[Decimal] = []
            for offset in range(1, max(1, cover_days) + 1):
                fd = today + timedelta(days=offset)
                vals = by_dow.get(fd.weekday())
                if vals:
                    mean_dow = sum(vals, ZERO_QTY) / Decimal(len(vals))
                    future_factors.append(mean_dow / ads)
            if future_factors:
                avg_factor = sum(future_factors, ZERO_QTY) / Decimal(len(future_factors))
                dow_factor = max(Decimal("0.70"), min(Decimal("1.50"), avg_factor))

        return _q3(ads), _q2(dow_factor), active_days

    async def get_suggestions(
        self,
        *,
        actor: Actor,
        lookback_days: Optional[int] = None,
        safety_days: Optional[int] = None,
        category_id: Optional[UUID] = None,
        classification_filter: Optional[str] = None,
    ) -> RestockSuggestionsResponse:
        now_local = datetime.now(self.tz)
        today = now_local.date()
        lookback = lookback_days or settings.RESTOCK_DEFAULT_LOOKBACK_DAYS
        safety = safety_days if safety_days is not None else settings.RESTOCK_DEFAULT_SAFETY_DAYS
        fast_waste_max = Decimal(str(settings.RESTOCK_FAST_WASTAGE_MAX))
        slow_waste_min = Decimal(str(settings.RESTOCK_SLOW_WASTAGE_MIN))
        spoil_cap_ratio = Decimal(str(settings.RESTOCK_SPOIL_CAP_RATIO))
        can_view_price = actor.role in ("MANAGER", "ADMIN")

        start_d = today - timedelta(days=lookback - 1)
        warnings: List[str] = []

        dims = await self.repo.list_product_dims()
        snapshot_date = await self.repo.get_latest_snapshot_date() or today
        snapshots = await self.repo.list_inventory_snapshots_by_date(snapshot_date)
        sales_rows = await self.repo.list_product_sales(start_d, today)
        wastage_rows = await self.repo.list_wastage(start_d, today)
        inbound_rows = await self.repo.list_inbound(start_d, today)

        min_days_map, incoming_po_map, supplier_map = await self._fetch_live_context(warnings)

        snap_by_pid = {s.product_id: s for s in snapshots}
        sales_by_pid: Dict[UUID, Dict[date, Decimal]] = defaultdict(dict)
        for s in sales_rows:
            sales_by_pid[s.product_id][s.report_date] = (
                sales_by_pid[s.product_id].get(s.report_date, ZERO_QTY) + s.quantity_sold
            )

        wastage_qty_by_pid: Dict[UUID, Decimal] = defaultdict(lambda: ZERO_QTY)
        for w in wastage_rows:
            wastage_qty_by_pid[w.product_id] += w.expired_quantity + w.damaged_quantity

        inbound_qty_by_pid: Dict[UUID, Decimal] = defaultdict(lambda: ZERO_QTY)
        for ib in inbound_rows:
            inbound_qty_by_pid[ib.product_id] += ib.received_quantity

        # Fallback nếu chưa có ProductDim (lần chạy đầu trước khi sync catalog)
        product_entries: List[Dict[str, Any]] = []
        if dims:
            for d in dims:
                if category_id is not None and d.category_id != category_id:
                    continue
                product_entries.append(
                    {
                        "product_id": d.product_id,
                        "sku": d.sku,
                        "name": d.name,
                        "unit": d.unit,
                        "category_id": d.category_id,
                        "status": d.status,
                        "price": d.price,
                        "effective_price": d.effective_price,
                        "is_on_sale": d.is_on_sale,
                        "sale_type": d.sale_type,
                        "shelf_life_days": d.shelf_life_days,
                        "supplier_id": d.last_supplier_id,
                        "last_unit_cost": d.last_unit_cost,
                    }
                )
        else:
            seen_pids = set()
            for snap in snapshots:
                if snap.product_id in seen_pids:
                    continue
                seen_pids.add(snap.product_id)
                product_entries.append(
                    {
                        "product_id": snap.product_id,
                        "sku": str(snap.product_id)[:8].upper(),
                        "name": snap.product_name,
                        "unit": "kg",
                        "category_id": None,
                        "status": "ACTIVE",
                        "price": ZERO_MONEY,
                        "effective_price": ZERO_MONEY,
                        "is_on_sale": False,
                        "sale_type": None,
                        "shelf_life_days": 7,
                        "supplier_id": None,
                        "last_unit_cost": ZERO_MONEY,
                    }
                )

        # Pass 1: tính các chỉ số & phân loại sơ bộ
        computed_items: List[RestockSuggestionItem] = []
        fast_by_category: Dict[Optional[UUID], List[RestockSuggestionItem]] = defaultdict(list)
        all_fast: List[RestockSuggestionItem] = []

        for entry in product_entries:
            pid: UUID = entry["product_id"]
            snap = snap_by_pid.get(pid)
            avail = (
                max(ZERO_QTY, snap.total_remaining - snap.total_reserved)
                if snap is not None
                else ZERO_QTY
            )
            expiring_qty = snap.expiring_soon_qty if snap is not None else ZERO_QTY
            incoming_po = incoming_po_map.get(pid, ZERO_QTY)

            sup_id: Optional[UUID] = entry["supplier_id"]
            sup = supplier_map.get(sup_id) if sup_id is not None else None
            sup_name = str(sup.get("name")) if sup and sup.get("name") else None
            lead_time = (
                int(sup.get("lead_time_days"))
                if sup and sup.get("lead_time_days") is not None
                else settings.RESTOCK_DEFAULT_LEAD_TIME_DAYS
            )
            cycle_days = (
                int(sup.get("order_cycle_days"))
                if sup and sup.get("order_cycle_days") is not None
                else settings.RESTOCK_DEFAULT_CYCLE_DAYS
            )
            cover_days = cycle_days + lead_time + safety

            ads, dow_factor, active_days = self._compute_weighted_ads_and_dow(
                sales_by_pid.get(pid, {}), today, lookback, cover_days
            )
            doc_days = (
                (avail / ads).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                if ads > ZERO_QTY
                else None
            )

            wasted_qty = wastage_qty_by_pid.get(pid, ZERO_QTY)
            received_qty = inbound_qty_by_pid.get(pid, ZERO_QTY)
            if received_qty > ZERO_QTY:
                wastage_rate = (wasted_qty / received_qty).quantize(
                    Decimal("0.0001"), rounding=ROUND_HALF_UP
                )
            elif wasted_qty > ZERO_QTY:
                wastage_rate = Decimal("1.0000")
            else:
                wastage_rate = Decimal("0.0000")

            shelf_life = max(1, int(entry["shelf_life_days"] or 7))
            need = ads * dow_factor * Decimal(cover_days) - avail - incoming_po
            spoil_cap = _q3(ads * Decimal(shelf_life) * spoil_cap_ratio)
            raw_suggested = max(ZERO_QTY, min(need, spoil_cap))
            suggested_qty = _round_by_unit(raw_suggested, entry["unit"])

            # Phân loại FAST / NORMAL / SLOW / NO_DATA
            if (
                active_days < 3
                and expiring_qty <= ZERO_QTY
                and wasted_qty <= ZERO_QTY
                and avail > ZERO_QTY
            ):
                cls_name = "NO_DATA"
            elif (
                (doc_days is None and avail > ZERO_QTY)
                or (doc_days is not None and doc_days > Decimal(shelf_life))
                or wastage_rate >= slow_waste_min
                or expiring_qty > ZERO_QTY
            ):
                cls_name = "SLOW"
            elif (
                ads > ZERO_QTY
                and wastage_rate < fast_waste_max
                and doc_days is not None
                and doc_days <= Decimal(lead_time + safety)
            ):
                cls_name = "FAST"
            else:
                cls_name = "NORMAL"

            min_days: Optional[int] = None
            if expiring_qty > ZERO_QTY:
                min_days = min_days_map.get(pid, settings.EXPIRING_SOON_DAYS)

            actions: List[RestockActionItem] = []
            if cls_name == "FAST" or (cls_name == "NORMAL" and suggested_qty > ZERO_QTY):
                if suggested_qty > ZERO_QTY:
                    actions.append(
                        RestockActionItem(
                            type="REORDER",
                            label="Đặt thêm",
                            message=(
                                f"Đề xuất nhập {suggested_qty.normalize()} {entry['unit']} "
                                f"(trần an toàn {spoil_cap.normalize()} {entry['unit']})."
                            ),
                            params={
                                "suggested_qty": str(suggested_qty),
                                "supplier_id": str(sup_id) if sup_id else None,
                            },
                        )
                    )

            if cls_name == "SLOW":
                if wastage_rate >= slow_waste_min:
                    reduce_pct = 50 if wastage_rate > Decimal("0.20") else 30
                    actions.append(
                        RestockActionItem(
                            type="REDUCE_NEXT_PO",
                            label=f"Giảm nhập {reduce_pct}%",
                            message=(
                                f"Tỷ lệ hao hụt {float(wastage_rate * 100):.1f}% cao — "
                                f"gợi ý giảm {reduce_pct}% lượng nhập kỳ tới."
                            ),
                            params={"reduce_percent": reduce_pct},
                        )
                    )
                if doc_days is not None and doc_days > Decimal(shelf_life):
                    actions.append(
                        RestockActionItem(
                            type="SPLIT_DELIVERY",
                            label="Chia nhỏ đợt nhập",
                            message=f"Tồn bán được ~{doc_days} ngày > hạn dùng {shelf_life} ngày.",
                            params={"doc_days": str(doc_days), "shelf_life_days": shelf_life},
                        )
                    )
                if wastage_rate > Decimal("0.20") and sup_id is not None:
                    actions.append(
                        RestockActionItem(
                            type="REVIEW_SUPPLIER",
                            label="Rà soát NCC",
                            message=f"Hao hụt > 20% từ {sup_name or 'NCC hiện tại'}, cân nhắc đổi NCC.",
                            params={"supplier_id": str(sup_id)},
                        )
                    )
                if ads <= ZERO_QTY and entry["status"] == "ACTIVE":
                    actions.append(
                        RestockActionItem(
                            type="MARK_OUT_OF_SEASON",
                            label="Tạm ngừng/trái mùa",
                            message=f"Không phát sinh doanh số trong {lookback} ngày qua.",
                            params={"product_id": str(pid)},
                        )
                    )
                if avail > ads or (ads <= ZERO_QTY and avail > ZERO_QTY):
                    sale_date = today if now_local.time() < time(19, 30) else today + timedelta(days=1)
                    starts_dt = datetime.combine(sale_date, time(17, 0), tzinfo=self.tz)
                    ends_dt = datetime.combine(sale_date, time(20, 0), tzinfo=self.tz)
                    base_p = Decimal(str(entry["price"] or "0"))
                    flash_p = _q2(base_p * Decimal("0.80")) if base_p > ZERO_MONEY else ZERO_MONEY
                    actions.append(
                        RestockActionItem(
                            type="FLASH_SALE",
                            label="Flash Sale 17h–20h",
                            message="Xả tồn bán chậm khung giờ vàng giảm 20%.",
                            params={
                                "discount_percent": 20,
                                "sale_price": str(flash_p),
                                "sale_type": "FLASH_SALE",
                                "starts_at": starts_dt.isoformat(),
                                "ends_at": ends_dt.isoformat(),
                                "reason": "Flash Sale khung giờ vàng xả hàng tồn chậm",
                            },
                        )
                    )

            if expiring_qty > ZERO_QTY and min_days is not None:
                if min_days <= 1:
                    disc_pct = 50
                elif min_days == 2:
                    disc_pct = 30
                else:
                    disc_pct = 15
                base_p = Decimal(str(entry["price"] or "0"))
                sale_p = _q2(base_p * (Decimal("100") - Decimal(disc_pct)) / Decimal("100"))
                exp_end = datetime.combine(
                    today + timedelta(days=max(0, min_days)),
                    time(23, 59, 59),
                    tzinfo=self.tz,
                )
                actions.append(
                    RestockActionItem(
                        type="EXPIRY_MARKDOWN",
                        label=f"Giảm giá -{disc_pct}% (còn {min_days} ngày)",
                        message=f"Có {expiring_qty.normalize()} {entry['unit']} cận date, đề xuất giảm {disc_pct}% thu hồi vốn.",
                        params={
                            "discount_percent": disc_pct,
                            "sale_price": str(sale_p),
                            "sale_type": "EXPIRY_MARKDOWN",
                            "starts_at": now_local.isoformat(),
                            "ends_at": exp_end.isoformat(),
                            "min_days_to_expiry": min_days,
                            "reason": f"Giảm giá hàng cận date (còn {min_days} ngày)",
                        },
                    )
                )

            unit_cost_val = _q2(Decimal(str(entry["last_unit_cost"] or "0")))
            est_cost = _q2(suggested_qty * unit_cost_val) if can_view_price else None

            item = RestockSuggestionItem(
                product_id=pid,
                sku=entry["sku"],
                name=entry["name"],
                unit=entry["unit"],
                category_id=entry["category_id"],
                status=entry["status"],
                price=_q2(Decimal(str(entry["price"] or "0"))) if can_view_price else None,
                effective_price=(
                    _q2(Decimal(str(entry["effective_price"] or "0")))
                    if can_view_price
                    else None
                ),
                is_on_sale=bool(entry["is_on_sale"]),
                sale_type=entry["sale_type"],
                shelf_life_days=shelf_life,
                supplier_id=sup_id,
                supplier_name=sup_name,
                lead_time_days=lead_time,
                order_cycle_days=cycle_days,
                last_unit_cost=unit_cost_val if can_view_price else None,
                ads=ads,
                dow_factor=dow_factor,
                available_qty=_q3(avail),
                incoming_po_qty=_q3(incoming_po),
                expiring_soon_qty=_q3(expiring_qty),
                min_days_to_expiry=min_days,
                doc_days=doc_days,
                wastage_rate=wastage_rate,
                classification=cls_name,  # type: ignore[arg-type]
                suggested_qty=suggested_qty,
                spoil_cap_qty=spoil_cap,
                estimated_po_cost=est_cost,
                actions=actions,
            )
            computed_items.append(item)
            if cls_name == "FAST":
                fast_by_category[item.category_id].append(item)
                all_fast.append(item)

        # Pass 2: gợi ý COMBO cho sản phẩm SLOW ghép với FAST cùng danh mục (hoặc top FAST)
        all_fast.sort(key=lambda x: x.ads, reverse=True)
        for cat_list in fast_by_category.values():
            cat_list.sort(key=lambda x: x.ads, reverse=True)
        for item in computed_items:
            if item.classification != "SLOW":
                continue
            candidates = fast_by_category.get(item.category_id) or all_fast
            partner = next((c for c in candidates if c.product_id != item.product_id), None)
            if partner is not None:
                item.actions.append(
                    RestockActionItem(
                        type="COMBO_SUGGEST",
                        label=f"Combo với {partner.name}",
                        message=f"Ghép bán kèm sản phẩm bán chạy '{partner.name}' để đẩy tồn.",
                        params={
                            "paired_product_id": str(partner.product_id),
                            "paired_product_name": partner.name,
                        },
                    )
                )

        summary = RestockSummaryMetrics(
            total_products=len(computed_items),
            fast_count=sum(1 for x in computed_items if x.classification == "FAST"),
            normal_count=sum(1 for x in computed_items if x.classification == "NORMAL"),
            slow_count=sum(1 for x in computed_items if x.classification == "SLOW"),
            no_data_count=sum(1 for x in computed_items if x.classification == "NO_DATA"),
            markdown_candidates=sum(
                1 for x in computed_items if x.expiring_soon_qty > ZERO_QTY
            ),
            reorder_candidates=sum(
                1 for x in computed_items if x.suggested_qty > ZERO_QTY
            ),
        )

        filtered = computed_items
        if classification_filter:
            cf = classification_filter.upper().strip()
            if cf == "MARKDOWN":
                filtered = [x for x in computed_items if x.expiring_soon_qty > ZERO_QTY]
            elif cf in ("FAST", "NORMAL", "SLOW", "NO_DATA"):
                filtered = [x for x in computed_items if x.classification == cf]

        priority = {"FAST": 0, "SLOW": 1, "NORMAL": 2, "NO_DATA": 3}
        filtered.sort(
            key=lambda x: (
                0 if x.expiring_soon_qty > ZERO_QTY else 1,
                priority.get(x.classification, 9),
                -x.suggested_qty,
                x.name,
            )
        )

        return RestockSuggestionsResponse(
            generated_at=datetime.now(timezone.utc),
            params={
                "lookback_days": lookback,
                "safety_days": safety,
                "fast_wastage_max": float(fast_waste_max),
                "slow_wastage_min": float(slow_waste_min),
                "spoil_cap_ratio": float(spoil_cap_ratio),
            },
            summary=summary,
            items=filtered,
            warnings=warnings,
        )
