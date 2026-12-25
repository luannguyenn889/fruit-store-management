"""Unit tests cho RestockService (ADS/DOC/Wastage/spoil_cap/Markdown/WAREHOUSE masking) & loại trừ EXPIRED khỏi doanh thu."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Dict, List
from uuid import uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx
from httpx import ASGITransport, AsyncClient
import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import settings
from app.core.deps import Actor
from app.db.base import Base
from app.db.session import get_db
from app.main import app as reporting_app
from app.models.reporting import (
    DailySalesSummary,
    InboundSummary,
    InventorySnapshot,
    ProductDim,
    ProductSalesSummary,
    WastageSummary,
)
from app.services.restock_service import RestockService
from app.services.sync_service import SyncService


def _today_vn():
    try:
        tz = ZoneInfo(settings.TIMEZONE)
    except ZoneInfoNotFoundError:
        tz = timezone(timedelta(hours=7))
    return datetime.now(tz).date()


@pytest_asyncio.fixture()
async def sf():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", echo=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    try:
        yield session_factory
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_restock_engine_classifications_markdown_fallback_and_masking(sf):
    today = _today_vn()
    cat_id = uuid4()
    sup_id = uuid4()
    fast_pid = uuid4()
    slow_pid = uuid4()
    nodata_pid = uuid4()
    exp1_pid = uuid4()

    async with sf() as s:
        s.add_all(
            [
                ProductDim(
                    product_id=fast_pid,
                    category_id=cat_id,
                    sku="FAST-01",
                    name="Cam sành",
                    unit="kg",
                    status="ACTIVE",
                    price=Decimal("40000.00"),
                    effective_price=Decimal("40000.00"),
                    shelf_life_days=7,
                    last_supplier_id=sup_id,
                    last_unit_cost=Decimal("25000.00"),
                ),
                ProductDim(
                    product_id=slow_pid,
                    category_id=cat_id,
                    sku="SLOW-01",
                    name="Lê Hàn Quốc",
                    unit="kg",
                    status="ACTIVE",
                    price=Decimal("100000.00"),
                    effective_price=Decimal("100000.00"),
                    shelf_life_days=5,
                    last_supplier_id=sup_id,
                    last_unit_cost=Decimal("70000.00"),
                ),
                ProductDim(
                    product_id=exp1_pid,
                    category_id=cat_id,
                    sku="EXP-01",
                    name="Dâu tây cận date",
                    unit="hop",
                    status="ACTIVE",
                    price=Decimal("80000.00"),
                    effective_price=Decimal("80000.00"),
                    shelf_life_days=4,
                    last_supplier_id=sup_id,
                    last_unit_cost=Decimal("50000.00"),
                ),
                ProductDim(
                    product_id=nodata_pid,
                    category_id=cat_id,
                    sku="NEW-01",
                    name="Mãng cầu mới",
                    unit="kg",
                    status="ACTIVE",
                    price=Decimal("60000.00"),
                    effective_price=Decimal("60000.00"),
                    shelf_life_days=6,
                ),
                InventorySnapshot(
                    snapshot_date=today,
                    product_id=fast_pid,
                    product_name="Cam sành",
                    total_remaining=Decimal("5.000"),
                    total_reserved=Decimal("0.000"),
                    expiring_soon_qty=Decimal("0.000"),
                    inventory_value=Decimal("125000.00"),
                ),
                InventorySnapshot(
                    snapshot_date=today,
                    product_id=slow_pid,
                    product_name="Lê Hàn Quốc",
                    total_remaining=Decimal("30.000"),
                    total_reserved=Decimal("0.000"),
                    expiring_soon_qty=Decimal("0.000"),
                    inventory_value=Decimal("2100000.00"),
                ),
                InventorySnapshot(
                    snapshot_date=today,
                    product_id=exp1_pid,
                    product_name="Dâu tây cận date",
                    total_remaining=Decimal("6.000"),
                    total_reserved=Decimal("0.000"),
                    expiring_soon_qty=Decimal("6.000"),
                    inventory_value=Decimal("300000.00"),
                ),
                InventorySnapshot(
                    snapshot_date=today,
                    product_id=nodata_pid,
                    product_name="Mãng cầu mới",
                    total_remaining=Decimal("4.000"),
                    total_reserved=Decimal("0.000"),
                    expiring_soon_qty=Decimal("0.000"),
                    inventory_value=Decimal("200000.00"),
                ),
                InboundSummary(
                    report_date=today - timedelta(days=5),
                    product_id=fast_pid,
                    supplier_id=sup_id,
                    received_quantity=Decimal("200.000"),
                ),
                InboundSummary(
                    report_date=today - timedelta(days=5),
                    product_id=slow_pid,
                    supplier_id=sup_id,
                    received_quantity=Decimal("50.000"),
                ),
                WastageSummary(
                    report_date=today - timedelta(days=1),
                    product_id=slow_pid,
                    product_name="Lê Hàn Quốc",
                    unit="kg",
                    expired_quantity=Decimal("8.000"),
                    damaged_quantity=Decimal("4.000"),
                    total_loss_cost=Decimal("840000.00"),
                ),
            ]
        )
        # 14 ngày bán cho FAST (10 kg/ngày gần đây, 5 kg/ngày tuần trước) và SLOW (1 kg/ngày)
        for offset in range(14):
            d = today - timedelta(days=offset)
            f_qty = Decimal("10.000") if offset < 7 else Decimal("5.000")
            s.add(
                ProductSalesSummary(
                    report_date=d,
                    product_id=fast_pid,
                    product_sku="FAST-01",
                    product_name="Cam sành",
                    unit="kg",
                    quantity_sold=f_qty,
                    revenue=f_qty * Decimal("40000"),
                    estimated_cogs=f_qty * Decimal("25000"),
                )
            )
            s.add(
                ProductSalesSummary(
                    report_date=d,
                    product_id=slow_pid,
                    product_sku="SLOW-01",
                    product_name="Lê Hàn Quốc",
                    unit="kg",
                    quantity_sold=Decimal("1.000"),
                    revenue=Decimal("100000"),
                    estimated_cogs=Decimal("70000"),
                )
            )
        await s.commit()

    def _inv_handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/lots/expiring"):
            return httpx.Response(
                200,
                json={
                    "near_expiry_lots": [
                        {"product_id": str(exp1_pid), "days_until_expiry": 1}
                    ]
                },
            )
        if req.url.path.endswith("/purchase-orders"):
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "items": [
                                {
                                    "product_id": str(fast_pid),
                                    "quantity_ordered": "10.000",
                                    "quantity_received": "0.000",
                                }
                            ]
                        }
                    ]
                },
            )
        if req.url.path.endswith("/suppliers"):
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "id": str(sup_id),
                            "name": "NCC Miền Tây",
                            "lead_time_days": 1,
                            "order_cycle_days": 2,
                        }
                    ]
                },
            )
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(_inv_handler)) as mc:
        async with sf() as s:
            res = await RestockService(s, http_client=mc).get_suggestions(
                actor=Actor(id=uuid4(), role="MANAGER"),
                lookback_days=14,
                safety_days=1,
            )

    by_pid = {i.product_id: i for i in res.items}
    fast = by_pid[fast_pid]
    slow = by_pid[slow_pid]
    exp1 = by_pid[exp1_pid]
    nodata = by_pid[nodata_pid]

    # ADS = 10*0.6 + 5*0.4 = 8.000 kg/ngày
    assert fast.ads == Decimal("8.000")
    assert fast.classification == "FAST"
    assert fast.incoming_po_qty == Decimal("10.000")
    assert fast.suggested_qty > Decimal("0")
    assert fast.suggested_qty <= fast.spoil_cap_qty
    assert fast.price == Decimal("40000.00")

    # SLOW: wastage 12/50 = 24% -> REDUCE_NEXT_PO 50%, REVIEW_SUPPLIER, COMBO_SUGGEST, FLASH_SALE
    assert slow.classification == "SLOW"
    slow_action_types = {a.type for a in slow.actions}
    assert "REDUCE_NEXT_PO" in slow_action_types
    assert "REVIEW_SUPPLIER" in slow_action_types
    assert "COMBO_SUGGEST" in slow_action_types
    assert "FLASH_SALE" in slow_action_types
    assert "SPLIT_DELIVERY" in slow_action_types

    # EXPIRY_MARKDOWN: còn 1 ngày -> -50%
    md = next(a for a in exp1.actions if a.type == "EXPIRY_MARKDOWN")
    assert md.params["discount_percent"] == 50
    assert Decimal(md.params["sale_price"]) == Decimal("40000.00")

    assert nodata.classification == "NO_DATA"

    # WAREHOUSE bị ẩn giá và chi phí
    async def _timeout_handler(_req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("timeout")

    async with httpx.AsyncClient(transport=httpx.MockTransport(_timeout_handler)) as mc_fail:
        async with sf() as s:
            wh_res = await RestockService(s, http_client=mc_fail).get_suggestions(
                actor=Actor(id=uuid4(), role="WAREHOUSE"),
            )
    assert len(wh_res.warnings) >= 1
    assert all(i.price is None and i.estimated_po_cost is None for i in wh_res.items)


@pytest.mark.asyncio
async def test_sync_excludes_expired_and_cancelled_refunded_from_revenue(sf):
    class _FakeSourceClient:
        async def fetch_catalog_products(self, request_id=None):
            return []

        async def fetch_inventory_lots(self, request_id=None):
            return []

        async def fetch_inventory_movements(self, request_id=None):
            return []

        async def fetch_payments(self, request_id=None):
            return []

        async def fetch_orders(self, request_id=None):
            now_iso = datetime.now(timezone.utc).isoformat()
            return [
                {
                    "id": str(uuid4()),
                    "channel": "ONLINE",
                    "status": "EXPIRED",
                    "payment_status": "REFUNDED",
                    "subtotal": "200000.00",
                    "discount_amount": "0.00",
                    "total_amount": "200000.00",
                    "created_at": now_iso,
                },
                {
                    "id": str(uuid4()),
                    "channel": "POS",
                    "status": "PAID",
                    "payment_status": "PAID",
                    "subtotal": "100000.00",
                    "discount_amount": "0.00",
                    "total_amount": "100000.00",
                    "created_at": now_iso,
                },
            ]

        async def fetch_order_detail(self, order_id, request_id=None):
            return {"items": []}

    async with sf() as s:
        await SyncService(s, source_client=_FakeSourceClient()).sync_all_read_models()
        rows = (await s.execute(select(DailySalesSummary))).scalars().all()
        assert len(rows) == 1
        assert rows[0].gross_revenue == Decimal("100000.00")
        assert rows[0].net_revenue == Decimal("100000.00")
        assert rows[0].cancelled_orders == 1
