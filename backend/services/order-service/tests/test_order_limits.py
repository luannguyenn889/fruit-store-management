"""
Module: tests.test_order_limits (Order Service)
Nhiệm vụ: Kiểm thử toàn bộ quy tắc giới hạn đơn hàng cấu hình được:
          - Trần tiền ONLINE khách thường vs GOLD/VIP (mặc định GOLD & VIP hưởng trần cao)
          - Trần tiền POS (STAFF bị chặn 403, MANAGER tạo được)
          - Trần số dòng sản phẩm (SKU) / đơn
          - Trần khối lượng đơn ONLINE (chỉ tính `kg` / `g`, bỏ qua `hop`)
          - Chống spam giữ kho: giới hạn đơn `PENDING_PAYMENT` CHỈ cho kênh ONLINE
          - Đảm bảo bị chặn trước khi gọi `reserve_inventory`
          - API `GET/PUT /api/v1/orders/limits` phân quyền MANAGER/ADMIN
"""

from decimal import Decimal
import json
from pathlib import Path
from typing import Any, Dict, Optional
from uuid import uuid4

import httpx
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
from app.main import app as order_app
from app.services.order_service import OrderService

_STAFF_ID = str(uuid4())
_MANAGER_ID = str(uuid4())


def _headers(role: str = "CUSTOMER", user_id: Optional[str] = None) -> Dict[str, str]:
    return {
        "X-Internal-Key": settings.INTERNAL_API_KEY,
        "X-User-Id": user_id or str(uuid4()),
        "X-User-Role": role,
        "X-Request-ID": "req-limits-test",
    }


@pytest_asyncio.fixture()
async def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_file = tmp_path / "order_limits_test.db"
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{db_file.as_posix()}", echo=False
    )
    session_factory = async_sessionmaker(
        bind=engine, class_=AsyncSession, expire_on_commit=False
    )

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    catalog_products: Dict[str, Dict[str, Any]] = {}
    reserve_calls: list[dict] = []

    async def _mock_upstream(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.startswith("/api/v1/catalog/products/"):
            pid = path.rstrip("/").split("/")[-1]
            prod = catalog_products.get(pid)
            return httpx.Response(200, json=prod) if prod else httpx.Response(404)
        if path == "/api/v1/inventory/reservations":
            data = json.loads(request.read().decode("utf-8"))
            reserve_calls.append(data)
            return httpx.Response(
                200,
                json={"id": str(uuid4()), "order_id": data["order_id"], "status": "ACTIVE"},
            )
        if path.startswith("/api/v1/inventory/reservations/") and (
            path.endswith("/commit") or path.endswith("/release")
        ):
            return httpx.Response(200, json={"status": "OK"})
        return httpx.Response(404)

    mock_http_client = httpx.AsyncClient(transport=httpx.MockTransport(_mock_upstream))
    original_init = OrderService.__init__

    def _patched_init(
        self: OrderService,
        session: AsyncSession,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        original_init(self, session, http_client=http_client or mock_http_client)

    monkeypatch.setattr(OrderService, "__init__", _patched_init)

    async def _override_get_db():
        async with session_factory() as session:
            yield session

    order_app.dependency_overrides[get_db] = _override_get_db

    async with AsyncClient(
        transport=ASGITransport(app=order_app), base_url="http://testserver"
    ) as client:
        yield {
            "client": client,
            "session_factory": session_factory,
            "catalog": catalog_products,
            "reserve_calls": reserve_calls,
        }

    order_app.dependency_overrides.clear()
    await mock_http_client.aclose()
    await engine.dispose()


def _add_product(env_dict: dict, price: str, unit: str = "kg") -> str:
    pid = str(uuid4())
    env_dict["catalog"][pid] = {
        "id": pid,
        "sku": f"SKU-{pid[:6]}",
        "name": f"Trái cây {unit}",
        "unit": unit,
        "price": price,
        "status": "ACTIVE",
    }
    return pid


async def _create_customer(env_dict: dict, user_id: str, tier: str = "STANDARD") -> str:
    client: AsyncClient = env_dict["client"]
    sf = env_dict["session_factory"]
    resp = await client.post(
        "/api/v1/customers",
        headers=_headers("MANAGER", _MANAGER_ID),
        json={
            "full_name": f"Khách {tier}",
            "phone": f"09{uuid4().int % 100000000:08d}",
            "user_id": user_id,
            "is_loyalty_member": tier != "STANDARD",
        },
    )
    assert resp.status_code == 201
    cid = resp.json()["id"]
    if tier != "STANDARD":
        from sqlalchemy import update
        from app.models.order import Customer
        from uuid import UUID

        async with sf() as session:
            await session.execute(
                update(Customer).where(Customer.id == UUID(cid)).values(tier=tier)
            )
            await session.commit()
    return cid


@pytest.mark.asyncio
async def test_limits_api_rbac_and_persistence(env: dict) -> None:
    client: AsyncClient = env["client"]

    get_resp = await client.get("/api/v1/orders/limits", headers=_headers("CUSTOMER"))
    assert get_resp.status_code == 200
    assert get_resp.json()["vip_tiers"] == ["GOLD", "VIP"]
    assert get_resp.json()["max_pending_orders_per_customer"] == 2

    payload = {
        "online_max_amount": "5000000.00",
        "online_vip_max_amount": "20000000.00",
        "vip_tiers": ["GOLD", "VIP"],
        "pos_max_amount": "40000000.00",
        "max_line_items": 10,
        "online_max_weight_kg": "25.000",
        "max_pending_orders_per_customer": 2,
    }
    staff_put = await client.put(
        "/api/v1/orders/limits", headers=_headers("STAFF", _STAFF_ID), json=payload
    )
    assert staff_put.status_code == 403

    mgr_put = await client.put(
        "/api/v1/orders/limits", headers=_headers("MANAGER", _MANAGER_ID), json=payload
    )
    assert mgr_put.status_code == 200
    assert Decimal(mgr_put.json()["online_max_amount"]) == Decimal("5000000.00")
    assert mgr_put.json()["max_line_items"] == 10


@pytest.mark.asyncio
async def test_online_amount_limits_standard_vs_gold_and_vip_no_reserve(env: dict) -> None:
    client: AsyncClient = env["client"]
    pid = _add_product(env, price="1500000.00", unit="kg")

    std_uid = str(uuid4())
    gold_uid = str(uuid4())
    vip_uid = str(uuid4())
    await _create_customer(env, std_uid, "STANDARD")
    await _create_customer(env, gold_uid, "GOLD")
    await _create_customer(env, vip_uid, "VIP")

    # 8 kg x 1.5M = 12M > 10M (STANDARD bị chặn trước khi giữ kho)
    r_std = await client.post(
        "/api/v1/orders",
        headers={**_headers("CUSTOMER", std_uid), "Idempotency-Key": f"std-{uuid4().hex}"},
        json={"channel": "ONLINE", "items": [{"product_id": pid, "quantity": "8.000"}]},
    )
    assert r_std.status_code == 422
    assert r_std.json()["code"] == "ORDER_AMOUNT_LIMIT_EXCEEDED"
    assert r_std.json()["details"]["suggestion"] == "WHOLESALE_QUOTE"
    assert len(env["reserve_calls"]) == 0

    # GOLD và VIP đặt 12M -> thành công (nằm trong trần 30M)
    for uid in (gold_uid, vip_uid):
        r_ok = await client.post(
            "/api/v1/orders",
            headers={**_headers("CUSTOMER", uid), "Idempotency-Key": f"ok-{uuid4().hex}"},
            json={"channel": "ONLINE", "items": [{"product_id": pid, "quantity": "8.000"}]},
        )
        assert r_ok.status_code == 201, r_ok.text

    # VIP đặt 25 kg x 1.5M = 37.5M (kể cả sau chiết khấu hạng VIP vẫn > 30M) -> bị chặn
    r_vip_over = await client.post(
        "/api/v1/orders",
        headers={**_headers("CUSTOMER", vip_uid), "Idempotency-Key": f"vo-{uuid4().hex}"},
        json={"channel": "ONLINE", "items": [{"product_id": pid, "quantity": "25.000"}]},
    )
    assert r_vip_over.status_code == 422
    assert r_vip_over.json()["code"] == "ORDER_AMOUNT_LIMIT_EXCEEDED"


@pytest.mark.asyncio
async def test_pos_amount_limit_staff_vs_manager(env: dict) -> None:
    client: AsyncClient = env["client"]
    pid = _add_product(env, price="6000000.00", unit="hop")

    # 9 hộp x 6M = 54M > 50M
    r_staff = await client.post(
        "/api/v1/orders",
        headers={**_headers("STAFF", _STAFF_ID), "Idempotency-Key": f"ps-{uuid4().hex}"},
        json={"channel": "POS", "items": [{"product_id": pid, "quantity": "9.000"}]},
    )
    assert r_staff.status_code == 403
    assert r_staff.json()["code"] == "ORDER_REQUIRES_MANAGER_APPROVAL"
    assert len(env["reserve_calls"]) == 0

    r_mgr = await client.post(
        "/api/v1/orders",
        headers={**_headers("MANAGER", _MANAGER_ID), "Idempotency-Key": f"pm-{uuid4().hex}"},
        json={"channel": "POS", "items": [{"product_id": pid, "quantity": "9.000"}]},
    )
    assert r_mgr.status_code == 201


@pytest.mark.asyncio
async def test_sku_and_weight_limits(env: dict) -> None:
    client: AsyncClient = env["client"]
    uid = str(uuid4())
    await _create_customer(env, uid, "STANDARD")

    # Hạ max_line_items = 2 để test nhanh
    await client.put(
        "/api/v1/orders/limits",
        headers=_headers("MANAGER", _MANAGER_ID),
        json={
            "online_max_amount": "10000000.00",
            "online_vip_max_amount": "30000000.00",
            "vip_tiers": ["GOLD", "VIP"],
            "pos_max_amount": "50000000.00",
            "max_line_items": 2,
            "online_max_weight_kg": "10.000",
            "max_pending_orders_per_customer": 2,
        },
    )

    p_kg = _add_product(env, price="10000.00", unit="kg")
    p_g = _add_product(env, price="10.00", unit="g")
    p_box = _add_product(env, price="50000.00", unit="hop")

    # 3 SKU > 2
    r_sku = await client.post(
        "/api/v1/orders",
        headers={**_headers("CUSTOMER", uid), "Idempotency-Key": f"sku-{uuid4().hex}"},
        json={
            "channel": "ONLINE",
            "items": [
                {"product_id": p_kg, "quantity": "1.000"},
                {"product_id": p_g, "quantity": "500.000"},
                {"product_id": p_box, "quantity": "1.000"},
            ],
        },
    )
    assert r_sku.status_code == 422
    assert r_sku.json()["code"] == "ORDER_TOO_MANY_ITEMS"

    # 9 kg + 2000 g = 11 kg > 10 kg
    r_weight = await client.post(
        "/api/v1/orders",
        headers={**_headers("CUSTOMER", uid), "Idempotency-Key": f"wt-{uuid4().hex}"},
        json={
            "channel": "ONLINE",
            "items": [
                {"product_id": p_kg, "quantity": "9.000"},
                {"product_id": p_g, "quantity": "2000.000"},
            ],
        },
    )
    assert r_weight.status_code == 422
    assert r_weight.json()["code"] == "ORDER_WEIGHT_LIMIT_EXCEEDED"

    # 20 hộp (không tính vào kg) -> hợp lệ
    r_box = await client.post(
        "/api/v1/orders",
        headers={**_headers("CUSTOMER", uid), "Idempotency-Key": f"bx-{uuid4().hex}"},
        json={"channel": "ONLINE", "items": [{"product_id": p_box, "quantity": "20.000"}]},
    )
    assert r_box.status_code == 201


@pytest.mark.asyncio
async def test_max_pending_orders_enforced_only_on_online(env: dict) -> None:
    client: AsyncClient = env["client"]
    pid = _add_product(env, price="100000.00", unit="kg")
    uid = str(uuid4())
    cid = await _create_customer(env, uid, "STANDARD")

    # Đơn ONLINE #1 & #2 thành công
    o1 = await client.post(
        "/api/v1/orders",
        headers={**_headers("CUSTOMER", uid), "Idempotency-Key": f"on1-{uuid4().hex}"},
        json={"channel": "ONLINE", "items": [{"product_id": pid, "quantity": "1.000"}]},
    )
    o2 = await client.post(
        "/api/v1/orders",
        headers={**_headers("CUSTOMER", uid), "Idempotency-Key": f"on2-{uuid4().hex}"},
        json={"channel": "ONLINE", "items": [{"product_id": pid, "quantity": "1.000"}]},
    )
    assert o1.status_code == 201 and o2.status_code == 201

    # Đơn ONLINE #3 bị chặn 409
    o3 = await client.post(
        "/api/v1/orders",
        headers={**_headers("CUSTOMER", uid), "Idempotency-Key": f"on3-{uuid4().hex}"},
        json={"channel": "ONLINE", "items": [{"product_id": pid, "quantity": "1.000"}]},
    )
    assert o3.status_code == 409
    assert o3.json()["code"] == "TOO_MANY_PENDING_ORDERS"
    assert len(o3.json()["details"]["pending_order_codes"]) == 2

    # POS cùng customer_id vẫn KHÔNG bị chặn
    pos_ok = await client.post(
        "/api/v1/orders",
        headers={**_headers("STAFF", _STAFF_ID), "Idempotency-Key": f"pos-{uuid4().hex}"},
        json={
            "channel": "POS",
            "customer_id": cid,
            "items": [{"product_id": pid, "quantity": "1.000"}],
        },
    )
    assert pos_ok.status_code == 201

    # Hủy 1 đơn ONLINE -> đặt được đơn #3
    cancel = await client.post(
        f"/api/v1/orders/{o1.json()['id']}/cancel",
        headers=_headers("CUSTOMER", uid),
        json={"reason": "Đổi ý"},
    )
    assert cancel.status_code == 200
    o3_retry = await client.post(
        "/api/v1/orders",
        headers={**_headers("CUSTOMER", uid), "Idempotency-Key": f"on3b-{uuid4().hex}"},
        json={"channel": "ONLINE", "items": [{"product_id": pid, "quantity": "1.000"}]},
    )
    assert o3_retry.status_code == 201
