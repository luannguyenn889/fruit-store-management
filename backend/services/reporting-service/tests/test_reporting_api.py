"""
Module: tests.test_reporting_api (Reporting Service)
Nhiệm vụ: Kiểm thử tự động cho toàn bộ nhiệm vụ Thành viên 3 (Mục 3.1 – 3.7, Sprint 3):
          1. `GET /api/v1/reports/revenue` (gom theo day / week / month, chặn khoảng ngày sai `400`).
          2. `GET /api/v1/reports/top-products` (sắp xếp theo `revenue` và `quantity`).
          3. `GET /api/v1/reports/inventory-summary` (tổng tồn, khả dụng, giá trị vốn, hàng cận hạn).
          4. `GET /api/v1/reports/wastage` (phân loại `expired_quantity`, `damaged_quantity`, `total_loss_cost`).
          5. `GET /api/v1/reports/dashboard` với 30 ngày dữ liệu phản hồi `<= 2.0s` (NFR-P05).
          6. RBAC (FR-H01): `WAREHOUSE` bị chặn `403` với `/revenue` & `/top-products`, xem được
             `/inventory-summary` & `/wastage`, và trên `/dashboard` bị che hoàn toàn số liệu doanh thu;
             `STAFF` và `CUSTOMER` bị chặn `403` ở cả 5 endpoint.
          7. Rà soát bất biến Audit Log toàn hệ thống (NFR-S11): không có API thường cho phép sửa/xóa
             bản ghi `audit-logs`, `movements`, `price-history` hay `events`.
"""

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
import time
from typing import Dict
from uuid import uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from httpx import ASGITransport, AsyncClient
import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.core.config import settings
from app.db.base import Base
from app.db.session import get_db
from app.main import app as reporting_app
from app.models.reporting import (
    DailySalesSummary,
    InventorySnapshot,
    ProductSalesSummary,
    SyncCheckpoint,
    WastageSummary,
)


def _today_vn():
    try:
        tz = ZoneInfo(settings.TIMEZONE)
    except ZoneInfoNotFoundError:
        tz = timezone(timedelta(hours=7))
    return datetime.now(tz).date()


def _headers(role: str) -> Dict[str, str]:
    return {
        "X-Internal-Key": settings.INTERNAL_API_KEY,
        "X-User-Id": str(uuid4()),
        "X-User-Role": role,
        "X-Request-ID": "req-report-test-001",
    }


@pytest_asyncio.fixture()
async def report_env(tmp_path: Path):
    """Khởi tạo DB SQLite Async nạp sẵn 30 ngày dữ liệu Read-Model mẫu."""
    db_file = tmp_path / "reporting_api_test.db"
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{db_file.as_posix()}", echo=False
    )
    session_factory = async_sessionmaker(
        bind=engine, class_=AsyncSession, expire_on_commit=False
    )

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    today = _today_vn()
    prod_mango = uuid4()
    prod_berry = uuid4()
    now_utc = datetime.now(timezone.utc)

    async with session_factory() as session:
        # Nạp 30 ngày doanh thu để kiểm tra gom nhóm & hiệu năng <= 2.0s
        for idx in range(30):
            d = today - timedelta(days=idx)
            session.add(
                DailySalesSummary(
                    report_date=d,
                    total_orders=5,
                    pos_orders=3,
                    online_orders=2,
                    cancelled_orders=1,
                    gross_revenue=Decimal("500000.00"),
                    discount_total=Decimal("50000.00"),
                    net_revenue=Decimal("450000.00"),
                    updated_at=now_utc,
                )
            )

        # Nạp sản phẩm bán chạy (Xoài cao doanh thu hơn, Dâu bán nhiều số lượng hơn ở 1 mục test)
        session.add_all(
            [
                ProductSalesSummary(
                    report_date=today,
                    product_id=prod_mango,
                    product_sku="XOAI-HL-01",
                    product_name="Xoài Cát Hòa Lộc",
                    unit="kg",
                    quantity_sold=Decimal("20.000"),
                    revenue=Decimal("1300000.00"),
                    estimated_cogs=Decimal("800000.00"),
                    updated_at=now_utc,
                ),
                ProductSalesSummary(
                    report_date=today,
                    product_id=prod_berry,
                    product_sku="DAU-DL-01",
                    product_name="Dâu tây Đà Lạt",
                    unit="hop",
                    quantity_sold=Decimal("35.000"),
                    revenue=Decimal("900000.00"),
                    estimated_cogs=Decimal("600000.00"),
                    updated_at=now_utc,
                ),
            ]
        )

        # Nạp ảnh chụp tồn kho (1 sản phẩm bình thường, 1 sản phẩm tồn thấp + cận hạn)
        session.add_all(
            [
                InventorySnapshot(
                    snapshot_date=today,
                    product_id=prod_mango,
                    product_name="Xoài Cát Hòa Lộc",
                    total_remaining=Decimal("50.000"),
                    total_reserved=Decimal("5.000"),
                    expiring_soon_qty=Decimal("0.000"),
                    inventory_value=Decimal("1600000.00"),
                ),
                InventorySnapshot(
                    snapshot_date=today,
                    product_id=prod_berry,
                    product_name="Dâu tây Đà Lạt",
                    total_remaining=Decimal("6.000"),
                    total_reserved=Decimal("1.000"),
                    expiring_soon_qty=Decimal("4.500"),
                    inventory_value=Decimal("540000.00"),
                ),
            ]
        )

        # Nạp hao hụt
        session.add(
            WastageSummary(
                report_date=today,
                product_id=prod_berry,
                product_name="Dâu tây Đà Lạt",
                unit="hop",
                expired_quantity=Decimal("2.000"),
                damaged_quantity=Decimal("1.500"),
                total_loss_cost=Decimal("315000.00"),
                updated_at=now_utc,
            )
        )

        session.add(
            SyncCheckpoint(
                source_service="order-service",
                last_synced_at=now_utc,
                status="SUCCESS",
                last_error=None,
            )
        )
        await session.commit()

    async def _override_get_db():
        async with session_factory() as s:
            yield s

    reporting_app.dependency_overrides[get_db] = _override_get_db

    async with AsyncClient(
        transport=ASGITransport(app=reporting_app), base_url="http://testserver"
    ) as client:
        yield {
            "client": client,
            "today": today,
            "prod_mango": str(prod_mango),
            "prod_berry": str(prod_berry),
        }

    reporting_app.dependency_overrides.clear()
    await engine.dispose()


async def test_revenue_and_top_products_reports(report_env):
    """Kiểm tra API doanh thu (day/week/month, lỗi khoảng ngày) và top sản phẩm bán chạy."""
    client: AsyncClient = report_env["client"]
    today = report_env["today"]
    mgr_h = _headers("MANAGER")

    # 30 ngày x 450,000 = 13,500,000.00
    rev_day = await client.get(
        "/api/v1/reports/revenue",
        headers=mgr_h,
        params={
            "period": "day",
            "from_date": (today - timedelta(days=29)).isoformat(),
            "to_date": today.isoformat(),
        },
    )
    assert rev_day.status_code == 200
    body = rev_day.json()
    assert body["summary"]["total_orders"] == 150
    assert Decimal(body["summary"]["net_revenue"]) == Decimal("13500000.00")
    assert Decimal(body["net_revenue"]) == Decimal("13500000.00")
    assert len(body["series"]) == 30
    assert len(body["daily"]) == 30

    # Gom theo tháng (month)
    rev_month = await client.get(
        "/api/v1/reports/revenue",
        headers=mgr_h,
        params={"period": "month"},
    )
    assert rev_month.status_code == 200
    assert len(rev_month.json()["series"]) >= 1

    # Khoảng ngày sai (from_date > to_date) -> 400 INVALID_DATE_RANGE
    bad_range = await client.get(
        "/api/v1/reports/revenue",
        headers=mgr_h,
        params={
            "from_date": today.isoformat(),
            "to_date": (today - timedelta(days=5)).isoformat(),
        },
    )
    assert bad_range.status_code == 400
    assert bad_range.json()["code"] == "INVALID_DATE_RANGE"

    # Top products theo doanh thu -> Xoài đứng đầu; theo sản lượng -> Dâu đứng đầu
    top_rev = await client.get(
        "/api/v1/reports/top-products",
        headers=mgr_h,
        params={"sort_by": "revenue"},
    )
    assert top_rev.status_code == 200
    assert top_rev.json()["items"][0]["product_id"] == report_env["prod_mango"]
    assert Decimal(top_rev.json()["items"][0]["gross_profit"]) == Decimal("500000.00")

    top_qty = await client.get(
        "/api/v1/reports/top-products",
        headers=mgr_h,
        params={"sort_by": "quantity"},
    )
    assert top_qty.status_code == 200
    assert top_qty.json()["items"][0]["product_id"] == report_env["prod_berry"]


async def test_inventory_wastage_and_dashboard_performance(report_env):
    """Kiểm tra báo cáo tồn kho, hao hụt và tốc độ phản hồi Dashboard <= 2.0s với 30 ngày dữ liệu."""
    client: AsyncClient = report_env["client"]
    wh_h = _headers("WAREHOUSE")
    admin_h = _headers("ADMIN")

    # Tồn kho
    inv = await client.get("/api/v1/reports/inventory-summary", headers=wh_h)
    assert inv.status_code == 200
    inv_data = inv.json()
    assert inv_data["total_products"] == 2
    assert Decimal(inv_data["total_remaining"]) == Decimal("56.000")
    assert Decimal(inv_data["total_reserved"]) == Decimal("6.000")
    assert Decimal(inv_data["total_available"]) == Decimal("50.000")
    assert Decimal(inv_data["total_inventory_value"]) == Decimal("2140000.00")
    assert Decimal(inv_data["expiring_soon_qty"]) == Decimal("4.500")

    # Hao hụt
    wst = await client.get("/api/v1/reports/wastage", headers=wh_h)
    assert wst.status_code == 200
    wst_data = wst.json()
    assert Decimal(wst_data["summary"]["total_expired_quantity"]) == Decimal("2.000")
    assert Decimal(wst_data["summary"]["total_damaged_quantity"]) == Decimal("1.500")
    assert Decimal(wst_data["summary"]["total_loss_cost"]) == Decimal("315000.00")
    assert len(wst_data["items"]) == 1

    # Dashboard ADMIN (đầy đủ doanh thu + thời gian phản hồi <= 2.0s theo NFR-P05)
    t0 = time.perf_counter()
    dash_admin = await client.get("/api/v1/reports/dashboard", headers=admin_h)
    elapsed = time.perf_counter() - t0
    assert dash_admin.status_code == 200
    assert elapsed <= 2.0
    da = dash_admin.json()
    assert da["has_data"] is True
    assert Decimal(da["kpis"]["today_revenue"]) == Decimal("450000.00")
    assert da["kpis"]["low_stock_count"] == 1
    assert da["kpis"]["expiring_soon_count"] == 1
    assert len(da["revenue_7d"]) == 7
    assert len(da["top_products_7d"]) == 2

    # Dashboard WAREHOUSE -> ẩn toàn bộ doanh thu & top bán chạy, chỉ giữ cảnh báo kho
    dash_wh = await client.get("/api/v1/reports/dashboard", headers=wh_h)
    assert dash_wh.status_code == 200
    dw = dash_wh.json()
    assert dw["kpis"]["today_revenue"] is None
    assert dw["kpis"]["avg_order_value"] is None
    assert dw["revenue_7d"] == []
    assert dw["top_products_7d"] == []
    assert dw["kpis"]["low_stock_count"] == 1
    assert dw["kpis"]["expiring_soon_count"] == 1
    assert Decimal(dw["kpis"]["today_wastage_cost"]) == Decimal("315000.00")


async def test_reporting_rbac_matrix_and_audit_log_immutability(report_env):
    """
    Kiểm tra ma trận phân quyền RBAC trên cả 5 endpoint báo cáo và xác nhận
    các API Audit Log / Sổ cái lịch sử toàn hệ thống không mở route sửa hoặc xóa (NFR-S11).
    """
    client: AsyncClient = report_env["client"]

    # WAREHOUSE bị 403 ở báo cáo tài chính
    wh_h = _headers("WAREHOUSE")
    assert (await client.get("/api/v1/reports/revenue", headers=wh_h)).status_code == 403
    assert (await client.get("/api/v1/reports/top-products", headers=wh_h)).status_code == 403

    # STAFF và CUSTOMER bị 403 trên toàn bộ 5 API báo cáo
    all_paths = (
        "/api/v1/reports/revenue",
        "/api/v1/reports/top-products",
        "/api/v1/reports/inventory-summary",
        "/api/v1/reports/wastage",
        "/api/v1/reports/dashboard",
    )
    for denied_role in ("STAFF", "CUSTOMER"):
        role_h = _headers(denied_role)
        for path in all_paths:
            resp = await client.get(path, headers=role_h)
            assert resp.status_code == 403, f"{path} phải chặn {denied_role}"

    # Rà soát mã nguồn các router lịch sử / audit log không có PUT/PATCH/DELETE (NFR-S11)
    repo_root = Path(__file__).resolve().parents[4]
    audit_files = [
        (repo_root / "backend/services/auth-service/app/api/v1/auth.py", "/audit-logs"),
        (repo_root / "backend/services/inventory-service/app/api/v1/lots.py", "/movements"),
        (repo_root / "backend/services/catalog-service/app/api/v1/catalog.py", "/price-history"),
        (repo_root / "backend/services/payment-service/app/api/v1/payments.py", "/events"),
    ]
    for file_path, route_keyword in audit_files:
        content = file_path.read_text(encoding="utf-8")
        for forbidden_verb in ("@router.put", "@router.patch", "@router.delete"):
            for line in content.splitlines():
                if forbidden_verb in line and route_keyword in line:
                    pytest.fail(
                        f"Phát hiện route cho phép sửa/xóa nhật ký bất biến tại {file_path}: {line}"
                    )
