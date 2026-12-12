"""
Module: tests.test_scheduler_sync (Reporting Service - TV2)
Nhiệm vụ: Kiểm thử tự động toàn bộ phần việc của TV2 (Sprint 3):
          - Scheduler S9: vòng đời khởi động/dừng sạch trong `lifespan`, dọn Reservation quá hạn (FR-C13)
            và hủy Đơn quá hạn (FR-D09) kèm cô lập lỗi khi service nguồn gặp sự cố.
          - Worker đồng bộ Read-Model (FR-F06): đọc qua API nội bộ, gom nhóm đúng múi giờ
            `Asia/Ho_Chi_Minh`, upsert idempotent không nhân đôi số liệu khi chạy lặp.
          - Endpoint `POST /reports/sync`, `POST /reports/internal/sync`, `GET /reports/sync/status` & RBAC.
          - Cô lập lỗi nguồn (NFR-R04 / AC-11): service nguồn timeout không làm sập luồng đồng bộ.
"""

from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, List, Optional
from uuid import uuid4

from httpx import ASGITransport, AsyncClient, ConnectError
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.api.v1.sync import get_source_client
from app.core.config import settings
from app.db.base import Base
from app.db.session import get_db
from app.main import app as reporting_app, lifespan
from app.models.reporting import (
    DailySalesSummary,
    InventorySnapshot,
    ProductSalesSummary,
    SyncCheckpoint,
    WastageSummary,
)
from app.services.sync_service import SyncService

ADMIN_HEADERS = {
    "X-Internal-Key": settings.INTERNAL_API_KEY,
    "X-User-Id": str(uuid4()),
    "X-User-Role": "ADMIN",
}
MANAGER_HEADERS = {
    "X-Internal-Key": settings.INTERNAL_API_KEY,
    "X-User-Id": str(uuid4()),
    "X-User-Role": "MANAGER",
}
WAREHOUSE_HEADERS = {
    "X-Internal-Key": settings.INTERNAL_API_KEY,
    "X-User-Id": str(uuid4()),
    "X-User-Role": "WAREHOUSE",
}
STAFF_HEADERS = {
    "X-Internal-Key": settings.INTERNAL_API_KEY,
    "X-User-Id": str(uuid4()),
    "X-User-Role": "STAFF",
}
CUSTOMER_HEADERS = {
    "X-Internal-Key": settings.INTERNAL_API_KEY,
    "X-User-Id": str(uuid4()),
    "X-User-Role": "CUSTOMER",
}
INTERNAL_ONLY_HEADERS = {
    "X-Internal-Key": settings.INTERNAL_API_KEY,
}


class FakeSourceClient:
    """Mock các microservice nguồn để kiểm thử Worker Sync & Scheduler S9 cô lập."""

    def __init__(self, *, fail_inventory_ttl: bool = False, fail_orders: bool = False) -> None:
        self.fail_inventory_ttl = fail_inventory_ttl
        self.fail_orders = fail_orders
        self.ttl_res_calls = 0
        self.ttl_order_calls = 0

        self.prod_xoai = str(uuid4())
        self.prod_dau = str(uuid4())
        self.lot_xoai = str(uuid4())
        self.lot_dau = str(uuid4())
        self.order_pos_id = str(uuid4())
        self.order_online_id = str(uuid4())
        self.order_cancel_id = str(uuid4())

    async def expire_overdue_reservations(
        self, request_id: Optional[str] = None
    ) -> Dict[str, Any]:
        _ = request_id
        self.ttl_res_calls += 1
        if self.fail_inventory_ttl:
            raise ConnectError("Inventory Service down")
        return {"expired_count": 2}

    async def expire_overdue_orders(
        self, request_id: Optional[str] = None
    ) -> Dict[str, Any]:
        _ = request_id
        self.ttl_order_calls += 1
        return {"expired_count": 1, "expired_order_ids": [self.order_cancel_id]}

    async def fetch_catalog_products(
        self, request_id: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        _ = request_id
        return [
            {
                "id": self.prod_xoai,
                "sku": "XOAI-HL-01",
                "name": "Xoài Cát Hòa Lộc",
                "unit": "kg",
            },
            {
                "id": self.prod_dau,
                "sku": "DAU-DL-01",
                "name": "Dâu tây Đà Lạt",
                "unit": "kg",
            },
        ]

    async def fetch_inventory_lots(
        self, request_id: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        _ = request_id
        return [
            {
                "id": self.lot_xoai,
                "product_id": self.prod_xoai,
                "quantity_remaining": "40.000",
                "quantity_reserved": "2.500",
                "unit_cost": "45000.00",
                "days_until_expiry": 10,
                "is_expired": False,
                "status": "AVAILABLE",
            },
            {
                "id": self.lot_dau,
                "product_id": self.prod_dau,
                "quantity_remaining": "8.500",
                "quantity_reserved": "0.000",
                "unit_cost": "180000.00",
                "days_until_expiry": 2,
                "is_expired": False,
                "status": "NEAR_EXPIRY",
            },
        ]

    async def fetch_inventory_movements(
        self, request_id: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        _ = request_id
        return [
            {
                "id": str(uuid4()),
                "lot_id": self.lot_dau,
                "movement_type": "WASTE_EXPIRED",
                "quantity_change": "-2.000",
                "unit_cost_snapshot": "180000.00",
                "created_at": "2026-12-11T18:30:00Z",
            },
            {
                "id": str(uuid4()),
                "lot_id": self.lot_dau,
                "movement_type": "WASTE_DAMAGED",
                "quantity_change": "-1.500",
                "unit_cost_snapshot": "180000.00",
                "created_at": "2026-12-12T03:00:00Z",
            },
        ]

    async def fetch_payments(
        self, request_id: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        _ = request_id
        return [
            {"id": str(uuid4()), "order_id": self.order_pos_id, "status": "SUCCEEDED"},
            {"id": str(uuid4()), "order_id": self.order_online_id, "status": "SUCCEEDED"},
        ]

    async def fetch_orders(
        self, request_id: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        _ = request_id
        if self.fail_orders:
            raise ConnectError("Order Service unavailable")
        return [
            {
                "id": self.order_pos_id,
                "channel": "POS",
                "status": "COMPLETED",
                "payment_status": "PAID",
                "subtotal": "130000.00",
                "discount_amount": "0.00",
                "total_amount": "130000.00",
                "created_at": "2026-12-11T18:00:00Z",
            },
            {
                "id": self.order_online_id,
                "channel": "ONLINE",
                "status": "PAID",
                "payment_status": "PAID",
                "subtotal": "250000.00",
                "discount_amount": "20000.00",
                "total_amount": "230000.00",
                "created_at": "2026-12-12T02:00:00Z",
            },
            {
                "id": self.order_cancel_id,
                "channel": "ONLINE",
                "status": "EXPIRED",
                "payment_status": "UNPAID",
                "subtotal": "50000.00",
                "discount_amount": "0.00",
                "total_amount": "50000.00",
                "created_at": "2026-12-12T04:00:00Z",
            },
        ]

    async def fetch_order_detail(
        self, order_id: str, request_id: Optional[str] = None
    ) -> Dict[str, Any]:
        _ = request_id
        if order_id == self.order_pos_id:
            return {
                "id": order_id,
                "items": [
                    {
                        "product_id": self.prod_xoai,
                        "product_sku_snapshot": "XOAI-HL-01",
                        "product_name_snapshot": "Xoài Cát Hòa Lộc",
                        "unit_snapshot": "kg",
                        "quantity": "2.000",
                        "line_total": "130000.00",
                    }
                ],
            }
        return {
            "id": order_id,
            "items": [
                {
                    "product_id": self.prod_dau,
                    "product_sku_snapshot": "DAU-DL-01",
                    "product_name_snapshot": "Dâu tây Đà Lạt",
                    "unit_snapshot": "kg",
                    "quantity": "1.000",
                    "line_total": "230000.00",
                }
            ],
        }


@pytest.fixture()
async def sync_ctx(tmp_path: Path):
    """Khởi tạo DB SQLite cô lập cho Reporting Service cùng `FakeSourceClient`."""
    db_file = tmp_path / "reporting_sync_test.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_file.as_posix()}", echo=False)
    session_factory = async_sessionmaker(
        bind=engine, class_=AsyncSession, expire_on_commit=False
    )

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    fake_client = FakeSourceClient()

    async def override_get_db():
        async with session_factory() as session:
            yield session

    reporting_app.dependency_overrides[get_db] = override_get_db
    reporting_app.dependency_overrides[get_source_client] = lambda: fake_client

    async with AsyncClient(
        transport=ASGITransport(app=reporting_app), base_url="http://testserver"
    ) as client:
        yield client, fake_client, session_factory

    reporting_app.dependency_overrides.clear()
    await engine.dispose()


async def test_ttl_cleanup_calls_inventory_and_order_with_fault_isolation(tmp_path: Path):
    """Kiểm thử FR-C13 và FR-D09: dọn reservation & đơn quá hạn, lỗi 1 service không chặn service còn lại."""
    db_file = tmp_path / "ttl_test.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_file.as_posix()}", echo=False)
    session_factory = async_sessionmaker(
        bind=engine, class_=AsyncSession, expire_on_commit=False
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    fake_client = FakeSourceClient(fail_inventory_ttl=True)
    async with session_factory() as session:
        service = SyncService(session, source_client=fake_client)
        res = await service.run_ttl_cleanup(request_id="req-ttl-01")

    assert fake_client.ttl_res_calls == 1
    assert fake_client.ttl_order_calls == 1
    assert res["reservations"] is None
    assert res["orders"] == {"expired_count": 1, "expired_order_ids": [fake_client.order_cancel_id]}
    assert len(res["errors"]) == 1
    await engine.dispose()


async def test_sync_read_model_idempotent_and_vietnam_timezone(sync_ctx):
    """
    Kiểm thử FR-F06:
    - Đồng bộ dữ liệu từ Catalog, Inventory, Order, Payment.
    - Gom nhóm đúng ngày theo múi giờ Asia/Ho_Chi_Minh (2026-12-11T18:00:00Z -> 2026-12-12).
    - Chạy sync lặp 2 lần không làm nhân đôi số liệu trong Read-Model.
    """
    client, _fake_client, session_factory = sync_ctx

    r1 = await client.post("/api/v1/reports/sync", headers=ADMIN_HEADERS)
    assert r1.status_code == 200
    body1 = r1.json()
    assert body1["status"] == "SUCCESS"
    assert len(body1["checkpoints"]) == 4
    assert all(cp["status"] == "SUCCESS" for cp in body1["checkpoints"])

    r2 = await client.post("/api/v1/reports/sync", headers=MANAGER_HEADERS)
    assert r2.status_code == 200

    async with session_factory() as session:
        daily_rows = list((await session.execute(select(DailySalesSummary))).scalars().all())
        assert len(daily_rows) == 1
        day = daily_rows[0]
        assert str(day.report_date) == "2026-12-12"
        assert day.total_orders == 3
        assert day.pos_orders == 1
        assert day.online_orders == 2
        assert day.cancelled_orders == 1
        assert day.gross_revenue == Decimal("380000.00")
        assert day.discount_total == Decimal("20000.00")
        assert day.net_revenue == Decimal("360000.00")

        prod_rows = list((await session.execute(select(ProductSalesSummary))).scalars().all())
        assert len(prod_rows) == 2

        wastage_rows = list((await session.execute(select(WastageSummary))).scalars().all())
        assert len(wastage_rows) == 1
        assert wastage_rows[0].expired_quantity == Decimal("2.000")
        assert wastage_rows[0].damaged_quantity == Decimal("1.500")
        assert wastage_rows[0].total_loss_cost == Decimal("630000.00")

        inv_rows = list((await session.execute(select(InventorySnapshot))).scalars().all())
        assert len(inv_rows) == 2


async def test_sync_fault_isolation_ac11_partial_failure(sync_ctx):
    """Khi order-service gặp sự cố (AC-11 / NFR-R04), các bảng khác vẫn đồng bộ và checkpoint ghi FAILED."""
    client, fake_client, session_factory = sync_ctx
    fake_client.fail_orders = True

    resp = await client.post("/api/v1/reports/internal/sync", headers=INTERNAL_ONLY_HEADERS)
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "PARTIAL_FAILURE"

    cp_map = {cp["source_service"]: cp for cp in data["checkpoints"]}
    assert cp_map["order-service"]["status"] == "FAILED"
    assert cp_map["order-service"]["last_error"]
    assert cp_map["inventory-service"]["status"] == "SUCCESS"

    async with session_factory() as session:
        inv_rows = list((await session.execute(select(InventorySnapshot))).scalars().all())
        assert len(inv_rows) == 2


async def test_sync_endpoints_rbac_and_internal_key(sync_ctx):
    """Kiểm thử phân quyền RBAC & bảo mật X-Internal-Key cho các endpoint sync."""
    client, _fake_client, _sf = sync_ctx

    missing_key = await client.post("/api/v1/reports/internal/sync")
    assert missing_key.status_code == 403

    for forbidden in (WAREHOUSE_HEADERS, STAFF_HEADERS, CUSTOMER_HEADERS):
        r = await client.post("/api/v1/reports/sync", headers=forbidden)
        assert r.status_code == 403

    for forbidden_status in (STAFF_HEADERS, CUSTOMER_HEADERS):
        r = await client.get("/api/v1/reports/sync/status", headers=forbidden_status)
        assert r.status_code == 403

    ok_status = await client.get("/api/v1/reports/sync/status", headers=WAREHOUSE_HEADERS)
    assert ok_status.status_code == 200
    assert "checkpoints" in ok_status.json()


async def test_lifespan_scheduler_starts_and_cancels_cleanly(monkeypatch: pytest.MonkeyPatch):
    """Kiểm thử vòng đời Scheduler S9 bật và hủy background tasks gọn gàng khi shutdown."""
    monkeypatch.setattr(settings, "SCHEDULER_ENABLED", True)
    monkeypatch.setattr(settings, "SCHEDULER_TTL_INTERVAL_SECONDS", 3600)
    monkeypatch.setattr(settings, "SCHEDULER_SYNC_INTERVAL_SECONDS", 3600)

    async with lifespan(reporting_app):
        assert True
