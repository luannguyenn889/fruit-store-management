"""
Module: tests.test_health_and_deps (Reporting Service)
Nhiệm vụ: Kiểm thử khói (Smoke Tests) cho khung nền tảng của Thành viên 1 (Sprint 3):
          - `GET /health` và `GET /api/v1/reports/health` trả `200` khi DB sẵn sàng,
            trả `503 DB_UNAVAILABLE` khi DB lỗi, đồng thời phản hồi `X-Request-ID`.
          - `verify_internal_key` từ chối request thiếu/sai `X-Internal-Key` (`403`).
          - `require_roles` kiểm soát đúng ma trận RBAC Reporting (`ADMIN`, `MANAGER`, `WAREHOUSE`
            vs `STAFF`, `CUSTOMER`).
          - Xác nhận đủ 5 bảng Read-Model trong `Base.metadata`, đầy đủ CHECK constraints,
            indexes và không có cột `Float` (NFR-K04).
"""

from uuid import uuid4

from fastapi import Depends
from httpx import ASGITransport, AsyncClient
from sqlalchemy import CheckConstraint, Float

import app.models as _reporting_models  # noqa: F401 - Nạp đầy đủ 5 ORM models trước khi kiểm tra metadata
from app.core.config import settings
from app.core.deps import Actor, require_roles, verify_internal_key
from app.db.base import Base
from app.db.session import get_db
from app.main import app as reporting_app


class _HealthyFakeSession:
    async def execute(self, _stmt):
        return 1


class _BrokenFakeSession:
    async def execute(self, _stmt):
        raise ConnectionError("PostgreSQL connection refused")


async def _override_healthy_db():
    yield _HealthyFakeSession()


async def _override_broken_db():
    yield _BrokenFakeSession()


@reporting_app.get("/_test/internal-only", dependencies=[Depends(verify_internal_key)])
async def _probe_internal_only():
    return {"ok": True}


@reporting_app.get(
    "/_test/revenue-only",
    dependencies=[Depends(verify_internal_key)],
)
async def _probe_revenue_only(
    actor: Actor = Depends(require_roles("MANAGER")),
):
    return {"actor_id": str(actor.id), "role": actor.role}


@reporting_app.get(
    "/_test/inventory-wastage",
    dependencies=[Depends(verify_internal_key)],
)
async def _probe_inventory_wastage(
    actor: Actor = Depends(require_roles("MANAGER", "WAREHOUSE")),
):
    return {"actor_id": str(actor.id), "role": actor.role}


async def test_health_endpoints_return_200_and_echo_request_id():
    """Kiểm tra `/health` và `/api/v1/reports/health` trả 200 và giữ `X-Request-ID`."""
    reporting_app.dependency_overrides[get_db] = _override_healthy_db
    try:
        async with AsyncClient(
            transport=ASGITransport(app=reporting_app), base_url="http://testserver"
        ) as client:
            resp = await client.get("/health", headers={"X-Request-ID": "req-rep-001"})
            assert resp.status_code == 200
            assert resp.headers.get("X-Request-ID") == "req-rep-001"
            assert resp.json() == {
                "status": "healthy",
                "service": "reporting-service",
                "database": "fruitstore_reporting_db",
            }

            gw_resp = await client.get("/api/v1/reports/health")
            assert gw_resp.status_code == 200
            assert gw_resp.headers.get("X-Request-ID")
            assert gw_resp.json()["service"] == "reporting-service"
    finally:
        reporting_app.dependency_overrides.clear()


async def test_health_endpoint_returns_503_when_db_unavailable():
    """Kiểm tra `/health` trả `503 DB_UNAVAILABLE` khi DB gặp sự cố."""
    reporting_app.dependency_overrides[get_db] = _override_broken_db
    try:
        async with AsyncClient(
            transport=ASGITransport(app=reporting_app), base_url="http://testserver"
        ) as client:
            resp = await client.get("/health")
            assert resp.status_code == 503
            data = resp.json()
            assert data["code"] == "DB_UNAVAILABLE"
    finally:
        reporting_app.dependency_overrides.clear()


async def test_verify_internal_key_blocks_direct_access():
    """Kiểm tra thiếu hoặc sai `X-Internal-Key` bị từ chối với mã `403 FORBIDDEN_DIRECT_ACCESS`."""
    async with AsyncClient(
        transport=ASGITransport(app=reporting_app), base_url="http://testserver"
    ) as client:
        missing = await client.get("/_test/internal-only")
        assert missing.status_code == 403
        assert missing.json()["code"] == "FORBIDDEN_DIRECT_ACCESS"

        wrong = await client.get(
            "/_test/internal-only", headers={"X-Internal-Key": "wrong-key"}
        )
        assert wrong.status_code == 403
        assert wrong.json()["code"] == "FORBIDDEN_DIRECT_ACCESS"

        ok = await client.get(
            "/_test/internal-only",
            headers={"X-Internal-Key": settings.INTERNAL_API_KEY},
        )
        assert ok.status_code == 200


async def test_require_roles_reporting_rbac_matrix():
    """Kiểm tra ma trận phân quyền RBAC trên header `X-User-Id` & `X-User-Role` từ Gateway."""
    user_id = str(uuid4())
    valid_key = {"X-Internal-Key": settings.INTERNAL_API_KEY}

    async with AsyncClient(
        transport=ASGITransport(app=reporting_app), base_url="http://testserver"
    ) as client:
        unauth = await client.get("/_test/revenue-only", headers=valid_key)
        assert unauth.status_code == 401
        assert unauth.json()["code"] == "UNAUTHORIZED"

        # Nhóm báo cáo doanh thu: chỉ MANAGER & ADMIN
        for allowed in ("MANAGER", "ADMIN"):
            res = await client.get(
                "/_test/revenue-only",
                headers={**valid_key, "X-User-Id": user_id, "X-User-Role": allowed},
            )
            assert res.status_code == 200
            assert res.json()["role"] == allowed

        for forbidden in ("WAREHOUSE", "STAFF", "CUSTOMER"):
            res = await client.get(
                "/_test/revenue-only",
                headers={**valid_key, "X-User-Id": user_id, "X-User-Role": forbidden},
            )
            assert res.status_code == 403
            assert res.json()["code"] == "FORBIDDEN"

        # Nhóm báo cáo tồn kho & hao hụt: MANAGER, WAREHOUSE, ADMIN
        for allowed in ("MANAGER", "WAREHOUSE", "ADMIN"):
            res = await client.get(
                "/_test/inventory-wastage",
                headers={**valid_key, "X-User-Id": user_id, "X-User-Role": allowed},
            )
            assert res.status_code == 200
            assert res.json()["role"] == allowed

        for forbidden in ("STAFF", "CUSTOMER"):
            res = await client.get(
                "/_test/inventory-wastage",
                headers={**valid_key, "X-User-Id": user_id, "X-User-Role": forbidden},
            )
            assert res.status_code == 403
            assert res.json()["code"] == "FORBIDDEN"


def test_models_schema_has_5_tables_check_constraints_indexes_and_no_float():
    """Xác nhận `Base.metadata` có đủ 5 bảng Read-Model, CHECK constraints, indexes và không có `Float`."""
    expected_tables = {
        "daily_sales_summary",
        "product_sales_summary",
        "wastage_summary",
        "inventory_snapshots",
        "sync_checkpoints",
    }
    assert expected_tables.issubset(set(Base.metadata.tables.keys()))

    for table_name in expected_tables:
        table = Base.metadata.tables[table_name]
        for col in table.columns:
            assert not isinstance(col.type, Float), (
                f"Cột {table_name}.{col.name} vi phạm NFR-K04 khi sử dụng Float."
            )

    daily_checks = {
        c.name
        for c in Base.metadata.tables["daily_sales_summary"].constraints
        if isinstance(c, CheckConstraint)
    }
    assert {
        "chk_daily_sales_total_orders_nonneg",
        "chk_daily_sales_pos_orders_nonneg",
        "chk_daily_sales_online_orders_nonneg",
        "chk_daily_sales_cancelled_orders_nonneg",
        "chk_daily_sales_gross_revenue_nonneg",
        "chk_daily_sales_discount_total_nonneg",
    }.issubset(daily_checks)

    product_sales_table = Base.metadata.tables["product_sales_summary"]
    assert {idx.name for idx in product_sales_table.indexes} >= {
        "idx_product_sales_date_rev"
    }

    sync_checks = {
        c.name
        for c in Base.metadata.tables["sync_checkpoints"].constraints
        if isinstance(c, CheckConstraint)
    }
    assert "chk_sync_checkpoints_status" in sync_checks
