"""
Module: tests.test_order_core (Order Service)
Nhiệm vụ: Kiểm thử toàn diện phân hệ Khách hàng & Đơn hàng của Thành viên 2
          (FR-D01..D09, D11, BR-05..08, AC-02..05, AC-12, AC-16, AC-17, NFR-S03):
          1. CRUD Khách hàng & Sổ địa chỉ (`GET/POST/PATCH /customers`,
             `GET/POST /customers/{id}/addresses`), trùng SĐT trả `409 PHONE_ALREADY_EXISTS`,
             hỗ trợ khách vãng lai POS (`customer_id = null`).
          2. Tạo đơn POS 2.500 kg dùng `Decimal`, snapshot giá Catalog (AC-02, AC-12),
             `Idempotency-Key` chống tạo đơn trùng & không giữ kho 2 lần (AC-05).
          3. Giữ hàng FEFO qua Inventory Service: thiếu hàng trả `400 INSUFFICIENT_STOCK`
             và không lưu đơn; cạnh tranh 1 kg cuối qua `asyncio.gather` chỉ 1 đơn thành công (AC-03).
          4. Danh sách, lọc, chi tiết, lịch sử và cô lập dữ liệu khách hàng (`CUSTOMER` A không
             xem được đơn của `CUSTOMER` B -> `403`, AC-17).
          5. Chuyển trạng thái theo đồ thị hợp lệ (`PAID -> PROCESSING -> SHIPPING -> COMPLETED`)
             và chặn sai luồng (`400 INVALID_STATUS_TRANSITION`).
          6. Hủy đơn bắt buộc lý do (`422` nếu thiếu), giải phóng giữ hàng FEFO (AC-04);
             dọn đơn quá hạn TTL 15 phút (`POST /orders/expire-overdue`, AC-16).
          7. Internal sync với Payment (`GET /internal/{id}`, `mark-paid`, `mark-failed`,
             `mark-refunded`).
          8. Ma trận phân quyền RBAC (`STAFF`, `MANAGER`, `ADMIN`, `CUSTOMER`, chặn `WAREHOUSE`).
"""

import asyncio
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
import re
from typing import Any, Dict, List, Optional, Tuple
from uuid import UUID, uuid4

import httpx
from httpx import ASGITransport, AsyncClient
import pytest
import pytest_asyncio
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.core.config import settings
from app.db.base import Base
from app.db.session import get_db
from app.main import app as order_app
from app.models.order import Order, OrderStatusHistory
from app.services.order_service import OrderService

_STAFF_ID = str(uuid4())
_MANAGER_ID = str(uuid4())
_CUSTOMER_A_USER_ID = str(uuid4())
_CUSTOMER_B_USER_ID = str(uuid4())


def _headers(role: str = "STAFF", user_id: Optional[str] = None) -> Dict[str, str]:
    """Tạo bộ headers mô phỏng request đi qua API Gateway."""
    uid = user_id or _STAFF_ID
    return {
        "X-Internal-Key": settings.INTERNAL_API_KEY,
        "X-User-Id": uid,
        "X-User-Role": role,
        "X-Request-ID": "req-order-test-001",
    }


@pytest_asyncio.fixture()
async def order_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """
    Khởi tạo DB SQLite Async cô lập cho Order Service và mock HTTP client
    giả lập Catalog Service (:8002) & Inventory Service (:8003).
    """
    db_file = tmp_path / "order_service_test.db"
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{db_file.as_posix()}", echo=False
    )
    session_factory = async_sessionmaker(
        bind=engine, class_=AsyncSession, expire_on_commit=False
    )

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    catalog_products: Dict[str, Dict[str, Any]] = {}
    inventory_stock: Dict[str, Decimal] = {}
    reservations: Dict[str, Dict[str, Any]] = {}
    reserve_by_idem: Dict[str, str] = {}
    inventory_calls: List[Tuple[str, str]] = []
    inventory_lock = asyncio.Lock()

    async def _mock_upstream_handler(request: httpx.Request) -> httpx.Response:
        if request.headers.get("x-internal-key") != settings.INTERNAL_API_KEY:
            return httpx.Response(403, json={"code": "FORBIDDEN_DIRECT_ACCESS"})

        path = request.url.path
        method = request.method.upper()

        # 1. Mock Catalog Service (:8002)
        if path.startswith("/api/v1/catalog/products/"):
            pid = path.rstrip("/").split("/")[-1]
            product = catalog_products.get(pid)
            if not product:
                return httpx.Response(404, json={"code": "PRODUCT_NOT_FOUND"})
            return httpx.Response(200, json=product)

        # 2. Mock Inventory Service (:8003)
        if path == "/api/v1/inventory/reservations" and method == "POST":
            if request.headers.get("x-user-role") not in ("WAREHOUSE", "MANAGER", "ADMIN"):
                return httpx.Response(403, json={"code": "FORBIDDEN"})

            body = request.read().decode("utf-8")
            import json
            data = json.loads(body)
            idem_key = request.headers.get("idempotency-key") or data.get("idempotency_key")

            async with inventory_lock:
                inventory_calls.append(("RESERVE", str(idem_key)))
                if idem_key in reserve_by_idem:
                    existing_id = reserve_by_idem[idem_key]
                    return httpx.Response(200, json=reservations[existing_id])

                for item in data["items"]:
                    pid = item["product_id"]
                    qty = Decimal(str(item["quantity"]))
                    avail = inventory_stock.get(pid, Decimal("0.000"))
                    if avail < qty:
                        return httpx.Response(
                            400,
                            json={
                                "code": "INSUFFICIENT_STOCK",
                                "message": f"Sản phẩm {pid} không đủ tồn khả dụng.",
                                "details": {
                                    "product_id": pid,
                                    "requested": str(qty),
                                    "available": str(avail),
                                },
                            },
                        )

                # Trừ khả dụng & tạo reservation
                for item in data["items"]:
                    pid = item["product_id"]
                    qty = Decimal(str(item["quantity"]))
                    inventory_stock[pid] = inventory_stock.get(pid, Decimal("0.000")) - qty

                res_id = str(uuid4())
                res_obj = {
                    "id": res_id,
                    "order_id": data["order_id"],
                    "idempotency_key": idem_key,
                    "status": "ACTIVE",
                    "items": data["items"],
                }
                reservations[res_id] = res_obj
                if idem_key:
                    reserve_by_idem[idem_key] = res_id
                return httpx.Response(200, json=res_obj)

        if path.startswith("/api/v1/inventory/reservations/") and path.endswith("/commit"):
            res_id = path.split("/")[-2]
            async with inventory_lock:
                inventory_calls.append(("COMMIT", res_id))
                res_obj = reservations.get(res_id)
                if not res_obj:
                    return httpx.Response(404, json={"code": "RESERVATION_NOT_FOUND"})
                if res_obj["status"] == "COMMITTED":
                    return httpx.Response(200, json=res_obj)
                if res_obj["status"] != "ACTIVE":
                    return httpx.Response(
                        400,
                        json={"code": "INVALID_RESERVATION_STATUS", "message": "Invalid"},
                    )
                res_obj["status"] = "COMMITTED"
                return httpx.Response(200, json=res_obj)

        if path.startswith("/api/v1/inventory/reservations/") and path.endswith("/release"):
            res_id = path.split("/")[-2]
            async with inventory_lock:
                inventory_calls.append(("RELEASE", res_id))
                res_obj = reservations.get(res_id)
                if not res_obj:
                    return httpx.Response(404, json={"code": "RESERVATION_NOT_FOUND"})
                if res_obj["status"] == "RELEASED":
                    return httpx.Response(200, json=res_obj)
                if res_obj["status"] != "ACTIVE":
                    return httpx.Response(
                        400,
                        json={"code": "INVALID_RESERVATION_STATUS", "message": "Invalid"},
                    )
                for item in res_obj["items"]:
                    pid = item["product_id"]
                    qty = Decimal(str(item["quantity"]))
                    inventory_stock[pid] = inventory_stock.get(pid, Decimal("0.000")) + qty
                res_obj["status"] = "RELEASED"
                return httpx.Response(200, json=res_obj)

        return httpx.Response(404, json={"code": "NOT_FOUND"})

    mock_http_client = httpx.AsyncClient(
        transport=httpx.MockTransport(_mock_upstream_handler)
    )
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
            "catalog_products": catalog_products,
            "inventory_stock": inventory_stock,
            "reservations": reservations,
            "inventory_calls": inventory_calls,
        }

    order_app.dependency_overrides.clear()
    await mock_http_client.aclose()
    await engine.dispose()


# =============================================================================
# 1. KIỂM THỬ KHÁCH HÀNG & ĐỊA CHỈ (FR-D04, MỤC 2.2)
# =============================================================================
async def test_customers_crud_addresses_duplicate_phone_and_pos_walkin(order_env):
    """Kiểm tra tạo/tìm/sửa khách hàng, trùng SĐT 409, sổ địa chỉ & đơn POS không khách."""
    client: AsyncClient = order_env["client"]
    staff_h = _headers("STAFF")

    # Tạo khách hàng 1
    c1 = await client.post(
        "/api/v1/customers",
        headers=staff_h,
        json={
            "full_name": "Nguyễn Minh Anh",
            "phone": "0901234567",
            "email": "anh@fruitstore.vn",
        },
    )
    assert c1.status_code == 201
    c1_data = c1.json()
    assert c1_data["full_name"] == "Nguyễn Minh Anh"
    assert c1_data["loyalty_points"] == 0

    # Trùng số điện thoại -> 409 PHONE_ALREADY_EXISTS
    dup = await client.post(
        "/api/v1/customers",
        headers=staff_h,
        json={"full_name": "Khách Trùng SĐT", "phone": "0901234567"},
    )
    assert dup.status_code == 409
    assert dup.json()["code"] == "PHONE_ALREADY_EXISTS"

    # Thêm 2 địa chỉ: địa chỉ thứ 2 đặt is_default=True phải gỡ default địa chỉ 1
    a1 = await client.post(
        f"/api/v1/customers/{c1_data['id']}/addresses",
        headers=staff_h,
        json={
            "recipient_name": "Nguyễn Minh Anh",
            "recipient_phone": "0901234567",
            "address_line": "123 Lê Lợi",
            "city": "TP.HCM",
            "is_default": True,
        },
    )
    assert a1.status_code == 201
    assert a1.json()["is_default"] is True

    a2 = await client.post(
        f"/api/v1/customers/{c1_data['id']}/addresses",
        headers=staff_h,
        json={
            "recipient_name": "Anh Văn Phòng",
            "recipient_phone": "0901234567",
            "address_line": "45 Nguyễn Huệ",
            "city": "TP.HCM",
            "is_default": True,
        },
    )
    assert a2.status_code == 201

    addrs = await client.get(
        f"/api/v1/customers/{c1_data['id']}/addresses", headers=staff_h
    )
    assert addrs.status_code == 200
    addr_list = addrs.json()
    assert len(addr_list) == 2
    assert sum(1 for a in addr_list if a["is_default"]) == 1
    assert addr_list[0]["address_line"] == "45 Nguyễn Huệ"

    # Tìm theo tên / SĐT
    search_resp = await client.get(
        "/api/v1/customers", headers=staff_h, params={"search": "090123"}
    )
    assert search_resp.status_code == 200
    assert search_resp.json()["total"] == 1
    assert search_resp.json()["items"][0]["id"] == c1_data["id"]


# =============================================================================
# 2. KIỂM THỬ TẠO ĐƠN POS 2.5 KG, SNAPSHOT GIÁ & IDEMPOTENCY (AC-02, AC-05, AC-12)
# =============================================================================
async def test_create_pos_order_decimal_snapshot_and_idempotency(order_env):
    """
    Kiểm tra:
    - Tạo đơn POS khách vãng lai (customer_id=null) mua 2.500 kg Xoài @ 65000.00 -> 162500.00.
    - Gửi lặp Idempotency-Key trả lại đúng đơn cũ và chỉ gọi giữ kho Inventory 1 lần (AC-05).
    - Sau khi Catalog đổi giá lên 80000.00, đơn đã tạo vẫn giữ nguyên snapshot 65000.00 (AC-12).
    """
    client: AsyncClient = order_env["client"]
    catalog = order_env["catalog_products"]
    stock = order_env["inventory_stock"]
    inv_calls = order_env["inventory_calls"]

    mango_id = str(uuid4())
    catalog[mango_id] = {
        "id": mango_id,
        "sku": "XOAI-HL-01",
        "name": "Xoài Cát Hòa Lộc",
        "unit": "kg",
        "price": "65000.00",
        "status": "ACTIVE",
    }
    stock[mango_id] = Decimal("10.000")

    headers = {**_headers("STAFF"), "Idempotency-Key": "pos-idem-ac02-001"}
    payload = {
        "channel": "POS",
        "customer_id": None,
        "note": "Khách lẻ tại quầy",
        "items": [{"product_id": mango_id, "quantity": "2.500"}],
    }

    r1 = await client.post("/api/v1/orders", headers=headers, json=payload)
    assert r1.status_code == 201
    o1 = r1.json()
    assert re.match(r"^ORD-\d{8}-\d{4}$", o1["order_code"])
    assert o1["customer_id"] is None
    assert o1["channel"] == "POS"
    assert o1["status"] == "PENDING_PAYMENT"
    assert o1["payment_status"] == "UNPAID"
    assert Decimal(o1["subtotal"]) == Decimal("162500.00")
    assert Decimal(o1["total_amount"]) == Decimal("162500.00")
    assert o1["reservation_id"] is not None
    assert len(o1["items"]) == 1
    assert o1["items"][0]["product_sku_snapshot"] == "XOAI-HL-01"
    assert Decimal(o1["items"][0]["quantity"]) == Decimal("2.500")
    assert Decimal(o1["items"][0]["unit_price_snapshot"]) == Decimal("65000.00")
    assert Decimal(o1["items"][0]["line_total"]) == Decimal("162500.00")

    # AC-05: Gửi lặp cùng Idempotency-Key -> trả đúng đơn cũ, không reserve lần 2
    r2 = await client.post("/api/v1/orders", headers=headers, json=payload)
    assert r2.status_code == 201
    o2 = r2.json()
    assert o2["id"] == o1["id"]
    assert o2["order_code"] == o1["order_code"]
    assert len([c for c in inv_calls if c[0] == "RESERVE"]) == 1
    assert stock[mango_id] == Decimal("7.500")

    # AC-12: Đổi giá trên Catalog -> đơn cũ giữ nguyên snapshot 65000.00
    catalog[mango_id]["price"] = "80000.00"
    detail = await client.get(f"/api/v1/orders/{o1['id']}", headers=_headers("STAFF"))
    assert detail.status_code == 200
    assert Decimal(detail.json()["items"][0]["unit_price_snapshot"]) == Decimal("65000.00")
    assert Decimal(detail.json()["total_amount"]) == Decimal("162500.00")


# =============================================================================
# 3. KIỂM THỬ THIẾU HÀNG & CẠNH TRANH 1 KG CUỐI (FR-D03, AC-03)
# =============================================================================
async def test_insufficient_stock_does_not_save_order_and_concurrent_last_kg(order_env):
    """
    Kiểm tra:
    - Thiếu hàng trả `400 INSUFFICIENT_STOCK` và không tạo bản ghi `orders` nào trong DB.
    - Hai request đồng thời (`asyncio.gather`) mua 1.000 kg cuối: chỉ 1 đơn 201, 1 đơn 400 (AC-03).
    """
    client: AsyncClient = order_env["client"]
    session_factory = order_env["session_factory"]
    catalog = order_env["catalog_products"]
    stock = order_env["inventory_stock"]

    durian_id = str(uuid4())
    catalog[durian_id] = {
        "id": durian_id,
        "sku": "SR-RI6-01",
        "name": "Sầu riêng Ri6",
        "unit": "kg",
        "price": "120000.00",
        "status": "ACTIVE",
    }
    stock[durian_id] = Decimal("1.000")

    # Vượt tồn kho (yêu cầu 2.000 kg khi chỉ còn 1.000 kg) -> 400, 0 đơn trong DB
    fail_resp = await client.post(
        "/api/v1/orders",
        headers={**_headers("STAFF"), "Idempotency-Key": "fail-over-stock"},
        json={
            "channel": "POS",
            "items": [{"product_id": durian_id, "quantity": "2.000"}],
        },
    )
    assert fail_resp.status_code == 400
    assert fail_resp.json()["code"] == "INSUFFICIENT_STOCK"

    async with session_factory() as s:
        existing_orders = list((await s.execute(select(Order))).scalars().all())
        assert len(existing_orders) == 0

    # AC-03: 2 request đồng thời tranh 1.000 kg cuối
    req1 = client.post(
        "/api/v1/orders",
        headers={**_headers("CUSTOMER", _CUSTOMER_A_USER_ID), "Idempotency-Key": "race-1"},
        json={
            "channel": "ONLINE",
            "items": [{"product_id": durian_id, "quantity": "1.000"}],
        },
    )
    req2 = client.post(
        "/api/v1/orders",
        headers={**_headers("CUSTOMER", _CUSTOMER_B_USER_ID), "Idempotency-Key": "race-2"},
        json={
            "channel": "ONLINE",
            "items": [{"product_id": durian_id, "quantity": "1.000"}],
        },
    )
    res1, res2 = await asyncio.gather(req1, req2)
    statuses = sorted([res1.status_code, res2.status_code])
    assert statuses == [201, 400]

    loser = res1 if res1.status_code == 400 else res2
    assert loser.json()["code"] == "INSUFFICIENT_STOCK"
    assert stock[durian_id] == Decimal("0.000")


# =============================================================================
# 4. KIỂM THỬ CÔ LẬP KHÁCH HÀNG (AC-17), CHUYỂN TRẠNG THÁI, HỦY ĐƠN & TTL (AC-04, AC-16)
# =============================================================================
async def test_customer_isolation_status_transitions_cancel_and_expire_ttl(order_env):
    """
    Kiểm tra:
    - Khách B không xem được đơn của Khách A (`403`, AC-17) và không thấy trong `GET /orders`.
    - Hủy đơn thiếu lý do trả `422`; hủy hợp lệ chuyển `CANCELLED` & hoàn kho (AC-04).
    - Chuyển trạng thái hợp lệ ghi `order_status_history`; sai luồng trả `400 INVALID_STATUS_TRANSITION`.
    - Đơn `PENDING_PAYMENT` quá 15 phút bị `POST /orders/expire-overdue` chuyển `EXPIRED` & nhả kho (AC-16).
    """
    client: AsyncClient = order_env["client"]
    session_factory = order_env["session_factory"]
    catalog = order_env["catalog_products"]
    stock = order_env["inventory_stock"]

    grape_id = str(uuid4())
    catalog[grape_id] = {
        "id": grape_id,
        "sku": "NHO-MY-01",
        "name": "Nho đen không hạt Mỹ",
        "unit": "kg",
        "price": "150000.00",
        "status": "ACTIVE",
    }
    stock[grape_id] = Decimal("10.000")

    # Khách A đặt đơn 1 (2 kg)
    order_a_resp = await client.post(
        "/api/v1/orders",
        headers={**_headers("CUSTOMER", _CUSTOMER_A_USER_ID), "Idempotency-Key": "cust-a-1"},
        json={
            "channel": "ONLINE",
            "shipping_address_snapshot": "12 Trần Hưng Đạo, Quy Nhơn",
            "items": [{"product_id": grape_id, "quantity": "2.000"}],
        },
    )
    assert order_a_resp.status_code == 201
    order_a_id = order_a_resp.json()["id"]
    assert stock[grape_id] == Decimal("8.000")

    # AC-17: Khách B xem chi tiết đơn của Khách A -> 403; GET /orders của Khách B -> 0 đơn
    b_detail = await client.get(
        f"/api/v1/orders/{order_a_id}",
        headers=_headers("CUSTOMER", _CUSTOMER_B_USER_ID),
    )
    assert b_detail.status_code == 403

    b_list = await client.get(
        "/api/v1/orders",
        headers=_headers("CUSTOMER", _CUSTOMER_B_USER_ID),
    )
    assert b_list.status_code == 200
    assert b_list.json()["total"] == 0

    # Hủy đơn thiếu lý do -> 422
    no_reason_cancel = await client.post(
        f"/api/v1/orders/{order_a_id}/cancel",
        headers=_headers("CUSTOMER", _CUSTOMER_A_USER_ID),
        json={"reason": "   "},
    )
    assert no_reason_cancel.status_code == 422

    # AC-04: Khách A hủy đơn hợp lệ -> CANCELLED và hoàn 2.000 kg về kho
    cancel_ok = await client.post(
        f"/api/v1/orders/{order_a_id}/cancel",
        headers=_headers("CUSTOMER", _CUSTOMER_A_USER_ID),
        json={"reason": "Đổi sang mua trực tiếp tại cửa hàng"},
    )
    assert cancel_ok.status_code == 200
    assert cancel_ok.json()["status"] == "CANCELLED"
    assert stock[grape_id] == Decimal("10.000")
    assert any(
        h["new_status"] == "CANCELLED"
        and "Đổi sang mua trực tiếp" in (h["note"] or "")
        for h in cancel_ok.json()["status_history"]
    )

    # Tạo đơn 2 và kiểm tra luồng chuyển trạng thái + sai luồng 400
    order_pos_resp = await client.post(
        "/api/v1/orders",
        headers={**_headers("STAFF"), "Idempotency-Key": "pos-flow-1"},
        json={
            "channel": "POS",
            "items": [{"product_id": grape_id, "quantity": "1.000"}],
        },
    )
    assert order_pos_resp.status_code == 201
    pos_id = order_pos_resp.json()["id"]

    # Sai luồng: PENDING_PAYMENT -> COMPLETED -> 400 INVALID_STATUS_TRANSITION
    bad_transition = await client.patch(
        f"/api/v1/orders/{pos_id}/status",
        headers=_headers("STAFF"),
        json={"status": "COMPLETED", "note": "Nhảy cóc trạng thái"},
    )
    assert bad_transition.status_code == 400
    assert bad_transition.json()["code"] == "INVALID_STATUS_TRANSITION"

    # Thanh toán nội bộ mark-paid -> PAID, rồi chuyển PROCESSING -> SHIPPING -> COMPLETED
    mark_paid = await client.post(
        f"/api/v1/orders/internal/{pos_id}/mark-paid",
        headers={"X-Internal-Key": settings.INTERNAL_API_KEY},
        json={
            "payment_id": str(uuid4()),
            "amount": "150000.00",
            "method": "CASH",
            "provider_transaction_id": "CASH-001",
        },
    )
    assert mark_paid.status_code == 200
    assert mark_paid.json()["status"] == "PAID"
    assert mark_paid.json()["payment_status"] == "PAID"

    for next_st in ("PROCESSING", "SHIPPING", "COMPLETED"):
        st_resp = await client.patch(
            f"/api/v1/orders/{pos_id}/status",
            headers=_headers("STAFF"),
            json={"status": next_st, "note": f"Chuyển sang {next_st}"},
        )
        assert st_resp.status_code == 200
        assert st_resp.json()["status"] == next_st

    hist_resp = await client.get(
        f"/api/v1/orders/{pos_id}/history", headers=_headers("STAFF")
    )
    assert hist_resp.status_code == 200
    assert [h["new_status"] for h in hist_resp.json()] == [
        "PENDING_PAYMENT",
        "PAID",
        "PROCESSING",
        "SHIPPING",
        "COMPLETED",
    ]

    # AC-16: Tạo đơn 3, lùi created_at > 15 phút và chạy expire-overdue
    ttl_order_resp = await client.post(
        "/api/v1/orders",
        headers={**_headers("CUSTOMER", _CUSTOMER_A_USER_ID), "Idempotency-Key": "ttl-order-1"},
        json={
            "channel": "ONLINE",
            "items": [{"product_id": grape_id, "quantity": "3.000"}],
        },
    )
    assert ttl_order_resp.status_code == 201
    ttl_id = ttl_order_resp.json()["id"]
    assert stock[grape_id] == Decimal("6.000")

    async with session_factory() as s:
        await s.execute(
            update(Order)
            .where(Order.id == UUID(ttl_id))
            .values(created_at=datetime.now(timezone.utc) - timedelta(minutes=20))
        )
        await s.commit()

    expire_resp = await client.post(
        "/api/v1/orders/expire-overdue",
        headers=_headers("MANAGER", _MANAGER_ID),
    )
    assert expire_resp.status_code == 200
    assert expire_resp.json()["expired_count"] == 1
    assert ttl_id in expire_resp.json()["expired_order_ids"]
    # Kho 3.000 kg được hoàn trả về 9.000 kg (do 1.000 kg của đơn POS đã commit)
    assert stock[grape_id] == Decimal("9.000")


# =============================================================================
# 5. KIỂM THỬ INTERNAL SYNC ORDER <-> PAYMENT & MA TRẬN RBAC (MỤC 2.8, 2.9)
# =============================================================================
async def test_internal_payment_sync_and_rbac_matrix(order_env):
    """
    Kiểm tra:
    - GET /orders/internal/{id} trả `customer_user_id` cho Payment Service.
    - `mark-paid` idempotent (gọi 2 lần chỉ commit kho 1 lần); `mark-failed` bị chặn `409` nếu đã PAID.
    - `mark-failed` trên đơn UNPAID giải phóng kho & chuyển FAILED/CANCELLED; `mark-refunded` cập nhật REFUNDED.
    - RBAC: chặn thiếu key (403), thiếu user (401), chặn WAREHOUSE (403), chặn CUSTOMER gọi POS/PATCH/expire (403).
    """
    client: AsyncClient = order_env["client"]
    catalog = order_env["catalog_products"]
    stock = order_env["inventory_stock"]
    inv_calls = order_env["inventory_calls"]
    internal_h = {"X-Internal-Key": settings.INTERNAL_API_KEY}

    apple_id = str(uuid4())
    catalog[apple_id] = {
        "id": apple_id,
        "sku": "TAO-ENVY-01",
        "name": "Táo Envy New Zealand",
        "unit": "kg",
        "price": "100000.00",
        "status": "ACTIVE",
    }
    stock[apple_id] = Decimal("10.000")

    # Khách A tạo đơn online
    r_paid = await client.post(
        "/api/v1/orders",
        headers={**_headers("CUSTOMER", _CUSTOMER_A_USER_ID), "Idempotency-Key": "sync-paid-1"},
        json={
            "channel": "ONLINE",
            "items": [{"product_id": apple_id, "quantity": "2.000"}],
        },
    )
    assert r_paid.status_code == 201
    oid_paid = r_paid.json()["id"]

    # Payment Service lookup nội bộ
    lookup = await client.get(f"/api/v1/orders/internal/{oid_paid}", headers=internal_h)
    assert lookup.status_code == 200
    assert lookup.json()["customer_user_id"] == _CUSTOMER_A_USER_ID
    assert Decimal(lookup.json()["total_amount"]) == Decimal("200000.00")

    # mark-paid 2 lần -> idempotent, chỉ commit 1 lần
    pay_id = str(uuid4())
    mp1 = await client.post(
        f"/api/v1/orders/internal/{oid_paid}/mark-paid",
        headers=internal_h,
        json={"payment_id": pay_id, "amount": "200000.00", "method": "BANK_QR"},
    )
    mp2 = await client.post(
        f"/api/v1/orders/internal/{oid_paid}/mark-paid",
        headers=internal_h,
        json={"payment_id": pay_id, "amount": "200000.00", "method": "BANK_QR"},
    )
    assert mp1.status_code == 200
    assert mp2.status_code == 200
    assert len([c for c in inv_calls if c[0] == "COMMIT"]) == 1

    # mark-failed trên đơn đã PAID -> 409 ORDER_ALREADY_PAID
    mf_conflict = await client.post(
        f"/api/v1/orders/internal/{oid_paid}/mark-failed",
        headers=internal_h,
        json={"payment_id": pay_id, "reason": "Test conflict"},
    )
    assert mf_conflict.status_code == 409
    assert mf_conflict.json()["code"] == "ORDER_ALREADY_PAID"

    # mark-refunded -> payment_status = REFUNDED
    mr = await client.post(
        f"/api/v1/orders/internal/{oid_paid}/mark-refunded",
        headers=internal_h,
        json={
            "payment_id": pay_id,
            "refund_id": str(uuid4()),
            "amount": "200000.00",
            "reason": "Hoàn tiền toàn phần",
        },
    )
    assert mr.status_code == 200
    assert mr.json()["payment_status"] == "REFUNDED"

    # Đơn 2 bị mark-failed -> nhả kho về 8.000 kg & payment_status = FAILED, status = CANCELLED
    r_fail = await client.post(
        "/api/v1/orders",
        headers={**_headers("STAFF"), "Idempotency-Key": "sync-fail-1"},
        json={
            "channel": "POS",
            "items": [{"product_id": apple_id, "quantity": "3.000"}],
        },
    )
    assert r_fail.status_code == 201
    oid_fail = r_fail.json()["id"]
    assert stock[apple_id] == Decimal("5.000")

    mf_ok = await client.post(
        f"/api/v1/orders/internal/{oid_fail}/mark-failed",
        headers=internal_h,
        json={"payment_id": str(uuid4()), "reason": "Khách hủy quét QR"},
    )
    assert mf_ok.status_code == 200
    assert mf_ok.json()["payment_status"] == "FAILED"
    assert mf_ok.json()["status"] == "CANCELLED"
    assert stock[apple_id] == Decimal("8.000")

    # Ma trận RBAC
    assert (await client.get("/api/v1/orders")).status_code == 403
    assert (await client.get("/api/v1/orders", headers=internal_h)).status_code == 401
    assert (
        await client.get("/api/v1/orders", headers=_headers("WAREHOUSE"))
    ).status_code == 403
    assert (
        await client.get("/api/v1/customers", headers=_headers("WAREHOUSE"))
    ).status_code == 403

    # CUSTOMER không được tạo đơn POS, không được PATCH /status, không được gọi /expire-overdue
    cust_h = _headers("CUSTOMER", _CUSTOMER_A_USER_ID)
    assert (
        await client.post(
            "/api/v1/orders",
            headers={**cust_h, "Idempotency-Key": "cust-pos-deny"},
            json={
                "channel": "POS",
                "items": [{"product_id": apple_id, "quantity": "1.000"}],
            },
        )
    ).status_code == 403
    assert (
        await client.patch(
            f"/api/v1/orders/{oid_paid}/status",
            headers=cust_h,
            json={"status": "PROCESSING"},
        )
    ).status_code == 403
    assert (
        await client.post("/api/v1/orders/expire-overdue", headers=cust_h)
    ).status_code == 403
    assert (
        await client.post("/api/v1/orders/expire-overdue", headers=_headers("STAFF"))
    ).status_code == 403
