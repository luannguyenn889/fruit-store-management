"""
Bộ kiểm thử QA & E2E tích hợp liên dịch vụ Order Service <-> Payment Service
Nhánh: test/order-payment-e2e (Sprint 2: Seed & QA Order-Payment)
"""

from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import threading
import time
from typing import Dict
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import create_engine, text

ROOT_DIR = Path(__file__).resolve().parents[2]
PYTHON_EXE = str(ROOT_DIR / ".venv" / "Scripts" / "python.exe")
ORDER_SERVICE_DIR = ROOT_DIR / "backend" / "services" / "order-service"
PAYMENT_SERVICE_DIR = ROOT_DIR / "backend" / "services" / "payment-service"

GATEWAY_URL = os.getenv("GATEWAY_URL", "http://localhost:8000")
MOCK_UPSTREAM_PORT = 18009
ORDER_PORT = 18004
PAYMENT_PORT = 18005

ORDER_BASE_URL = f"http://127.0.0.1:{ORDER_PORT}"
PAYMENT_BASE_URL = f"http://127.0.0.1:{PAYMENT_PORT}"
INTERNAL_KEY = "fruitstore_internal_gateway_key_2026"

SAMPLE_PRODUCT_ID = "11111111-1111-1111-1111-111111111111"


class _MockCatalogInventoryHandler(BaseHTTPRequestHandler):
    """Giả lập Catalog Service & Inventory Service để test luồng Order-Payment độc lập."""

    def log_message(self, format: str, *args) -> None:
        return

    def _send_json(self, status_code: int, payload: dict) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status_code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        if self.path.startswith("/api/v1/catalog/products/"):
            pid = self.path.rstrip("/").split("/")[-1]
            self._send_json(
                200,
                {
                    "id": pid,
                    "sku": "QA-XOAI-01",
                    "name": "Xoài Cát Hòa Lộc QA",
                    "unit": "kg",
                    "price": "75000.00",
                    "status": "ACTIVE",
                },
            )
            return
        self._send_json(404, {"code": "NOT_FOUND"})

    def do_POST(self) -> None:
        if self.path == "/api/v1/inventory/reservations":
            self._send_json(
                200,
                {
                    "id": str(uuid4()),
                    "status": "ACTIVE",
                    "items": [],
                },
            )
            return
        if self.path.startswith("/api/v1/inventory/reservations/") and (
            self.path.endswith("/commit") or self.path.endswith("/release")
        ):
            res_id = self.path.split("/")[-2]
            new_status = "COMMITTED" if self.path.endswith("/commit") else "RELEASED"
            self._send_json(200, {"id": res_id, "status": new_status})
            return
        self._send_json(404, {"code": "NOT_FOUND"})


def _wait_until_ready(url: str, timeout_sec: float = 20.0) -> None:
    deadline = time.time() + timeout_sec
    while time.time() < deadline:
        try:
            resp = httpx.get(f"{url}/openapi.json", timeout=1.0)
            if resp.status_code == 200:
                return
        except Exception:
            time.sleep(0.3)
    raise RuntimeError(f"Service tại {url} không khởi động kịp trong {timeout_sec}s")


def _cleanup_qa_records() -> None:
    """Dọn dẹp các bản ghi tạo ra trong lúc chạy QA E2E (giữ nguyên dữ liệu seed)."""
    pay_engine = create_engine(
        "postgresql+psycopg2://postgres:123456@localhost:5432/fruitstore_payment_db"
    )
    ord_engine = create_engine(
        "postgresql+psycopg2://postgres:123456@localhost:5432/fruitstore_order_db"
    )
    try:
        with pay_engine.begin() as conn:
            conn.execute(
                text(
                    "DELETE FROM refunds WHERE payment_id IN "
                    "(SELECT id FROM payments WHERE idempotency_key LIKE 'qa-e2e-%')"
                )
            )
            conn.execute(
                text("DELETE FROM payments WHERE idempotency_key LIKE 'qa-e2e-%'")
            )
    except Exception:
        pass
    finally:
        pay_engine.dispose()

    try:
        with ord_engine.begin() as conn:
            conn.execute(
                text("DELETE FROM orders WHERE idempotency_key LIKE 'qa-e2e-%'")
            )
            conn.execute(
                text("DELETE FROM customers WHERE phone = '0988777666'")
            )
    except Exception:
        pass
    finally:
        ord_engine.dispose()


@pytest.fixture(scope="module")
def live_order_payment_services():
    """Khởi chạy đồng thời Order Service (:18004) và Payment Service (:18005) cho E2E."""
    mock_server = ThreadingHTTPServer(
        ("127.0.0.1", MOCK_UPSTREAM_PORT), _MockCatalogInventoryHandler
    )
    mock_thread = threading.Thread(target=mock_server.serve_forever, daemon=True)
    mock_thread.start()

    base_env = os.environ.copy()
    base_env["INTERNAL_API_KEY"] = INTERNAL_KEY

    order_env = base_env.copy()
    order_env["PORT"] = str(ORDER_PORT)
    order_env["CATALOG_SERVICE_URL"] = f"http://127.0.0.1:{MOCK_UPSTREAM_PORT}"
    order_env["INVENTORY_SERVICE_URL"] = f"http://127.0.0.1:{MOCK_UPSTREAM_PORT}"

    payment_env = base_env.copy()
    payment_env["PORT"] = str(PAYMENT_PORT)
    payment_env["ORDER_SERVICE_URL"] = ORDER_BASE_URL

    order_proc = subprocess.Popen(
        [
            PYTHON_EXE,
            "-m",
            "uvicorn",
            "app.main:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(ORDER_PORT),
        ],
        cwd=str(ORDER_SERVICE_DIR),
        env=order_env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    payment_proc = subprocess.Popen(
        [
            PYTHON_EXE,
            "-m",
            "uvicorn",
            "app.main:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(PAYMENT_PORT),
        ],
        cwd=str(PAYMENT_SERVICE_DIR),
        env=payment_env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    try:
        _wait_until_ready(ORDER_BASE_URL)
        _wait_until_ready(PAYMENT_BASE_URL)
        yield {
            "order_url": ORDER_BASE_URL,
            "payment_url": PAYMENT_BASE_URL,
        }
    finally:
        payment_proc.terminate()
        order_proc.terminate()
        payment_proc.wait(timeout=5)
        order_proc.wait(timeout=5)
        mock_server.shutdown()
        _cleanup_qa_records()


def _headers(role: str = "STAFF", user_id: str | None = None) -> Dict[str, str]:
    return {
        "X-Internal-Key": INTERNAL_KEY,
        "X-User-Id": user_id or "22222222-2222-2222-2222-222222222222",
        "X-User-Role": role,
    }


@pytest.mark.asyncio
async def test_tc01_verify_seeded_orders_and_payments(live_order_payment_services):
    """TC-01: Xác minh dữ liệu mẫu từ seed.py tồn tại đầy đủ và khớp giữa 2 service."""
    async with httpx.AsyncClient(timeout=10.0) as client:
        ord_resp = await client.get(
            f"{ORDER_BASE_URL}/api/v1/orders",
            headers=_headers("MANAGER"),
            params={"search": "ORD-2026-"},
        )
        assert ord_resp.status_code == 200
        orders = ord_resp.json()["items"]
        seed_codes = {o["order_code"]: o for o in orders}
        assert {"ORD-2026-0001", "ORD-2026-0002", "ORD-2026-0003"}.issubset(
            seed_codes.keys()
        )
        assert seed_codes["ORD-2026-0001"]["status"] == "PAID"
        assert seed_codes["ORD-2026-0002"]["status"] == "PENDING_PAYMENT"
        assert seed_codes["ORD-2026-0003"]["status"] == "COMPLETED"

        pay_resp = await client.get(
            f"{PAYMENT_BASE_URL}/api/v1/payments",
            headers=_headers("MANAGER"),
            params={"q": "ORD-2026-"},
        )
        assert pay_resp.status_code == 200
        payments = pay_resp.json()["items"]
        pay_by_order = {p["order_code"]: p for p in payments}
        assert pay_by_order["ORD-2026-0001"]["status"] == "SUCCEEDED"
        assert Decimal(pay_by_order["ORD-2026-0001"]["amount"]) == Decimal("170000.00")
        assert pay_by_order["ORD-2026-0002"]["status"] == "PENDING"
        assert Decimal(pay_by_order["ORD-2026-0002"]["amount"]) == Decimal("230000.00")


@pytest.mark.asyncio
async def test_tc02_online_order_bank_qr_webhook_callback_and_idempotency(
    live_order_payment_services,
):
    """TC-02: Tạo đơn ONLINE -> tạo BANK_QR -> webhook SUCCEEDED đồng bộ Order PAID & idempotent."""
    async with httpx.AsyncClient(timeout=10.0) as client:
        create_ord = await client.post(
            f"{ORDER_BASE_URL}/api/v1/orders",
            headers={**_headers("CUSTOMER"), "Idempotency-Key": f"qa-e2e-ord-{uuid4()}"},
            json={
                "channel": "ONLINE",
                "shipping_address_snapshot": "123 Nguyễn Huệ, Q.1, TP.HCM",
                "note": "QA E2E Bank QR flow",
                "items": [{"product_id": SAMPLE_PRODUCT_ID, "quantity": "2.000"}],
            },
        )
        assert create_ord.status_code == 201
        order_data = create_ord.json()
        order_id = order_data["id"]
        assert order_data["status"] == "PENDING_PAYMENT"
        assert Decimal(order_data["total_amount"]) == Decimal("150000.00")

        create_pay = await client.post(
            f"{PAYMENT_BASE_URL}/api/v1/payments",
            headers={**_headers("CUSTOMER"), "Idempotency-Key": f"qa-e2e-pay-{uuid4()}"},
            json={"order_id": order_id, "method": "BANK_QR"},
        )
        assert create_pay.status_code == 201
        pay_data = create_pay.json()
        payment_id = pay_data["id"]
        assert pay_data["status"] == "PENDING"
        assert Decimal(pay_data["amount"]) == Decimal("150000.00")
        assert pay_data["qr_url"] is not None
        assert order_data["order_code"] in pay_data["qr_content"]

        cb_payload = {
            "payment_id": payment_id,
            "provider_event_id": f"EVT-QA-{uuid4()}",
            "provider_transaction_id": f"TXN-QA-{uuid4()}",
            "status": "SUCCEEDED",
            "raw_payload": {"bank": "VCB", "qa_test": True},
        }
        cb1 = await client.post(
            f"{PAYMENT_BASE_URL}/api/v1/payments/callback",
            headers={"X-Internal-Key": INTERNAL_KEY},
            json=cb_payload,
        )
        assert cb1.status_code == 200
        assert cb1.json()["status"] == "SUCCEEDED"

        ord_after = await client.get(
            f"{ORDER_BASE_URL}/api/v1/orders/{order_id}",
            headers=_headers("STAFF"),
        )
        assert ord_after.status_code == 200
        assert ord_after.json()["status"] == "PAID"
        assert ord_after.json()["payment_status"] == "PAID"

        cb2 = await client.post(
            f"{PAYMENT_BASE_URL}/api/v1/payments/callback",
            headers={"X-Internal-Key": INTERNAL_KEY},
            json=cb_payload,
        )
        assert cb2.status_code == 200
        assert cb2.json()["status"] == "SUCCEEDED"


@pytest.mark.asyncio
async def test_tc03_pos_cash_payment_and_staff_confirm_sync(live_order_payment_services):
    """TC-03: Đơn POS -> thanh toán tiền mặt CASH -> STAFF confirm đồng bộ Order sang PAID."""
    async with httpx.AsyncClient(timeout=10.0) as client:
        create_ord = await client.post(
            f"{ORDER_BASE_URL}/api/v1/orders",
            headers={**_headers("STAFF"), "Idempotency-Key": f"qa-e2e-pos-{uuid4()}"},
            json={
                "channel": "POS",
                "items": [{"product_id": SAMPLE_PRODUCT_ID, "quantity": "1.000"}],
            },
        )
        assert create_ord.status_code == 201
        order_id = create_ord.json()["id"]

        create_pay = await client.post(
            f"{PAYMENT_BASE_URL}/api/v1/payments",
            headers={**_headers("STAFF"), "Idempotency-Key": f"qa-e2e-cash-{uuid4()}"},
            json={"order_id": order_id, "method": "CASH"},
        )
        assert create_pay.status_code == 201
        payment_id = create_pay.json()["id"]

        confirm_resp = await client.post(
            f"{PAYMENT_BASE_URL}/api/v1/payments/{payment_id}/confirm",
            headers=_headers("STAFF"),
            json={"provider_transaction_id": f"CASH-RECEIPT-{uuid4()}"},
        )
        assert confirm_resp.status_code == 200
        assert confirm_resp.json()["status"] == "SUCCEEDED"

        ord_detail = await client.get(
            f"{ORDER_BASE_URL}/api/v1/orders/{order_id}",
            headers=_headers("STAFF"),
        )
        assert ord_detail.status_code == 200
        assert ord_detail.json()["status"] == "PAID"
        assert ord_detail.json()["payment_status"] == "PAID"


@pytest.mark.asyncio
async def test_tc04_reject_mismatched_amount_and_duplicate_paid_order(
    live_order_payment_services,
):
    """TC-04: Chặn tạo giao dịch lệch số tiền đơn hàng & chặn thanh toán lại đơn đã PAID."""
    async with httpx.AsyncClient(timeout=10.0) as client:
        create_ord = await client.post(
            f"{ORDER_BASE_URL}/api/v1/orders",
            headers={**_headers("STAFF"), "Idempotency-Key": f"qa-e2e-guard-{uuid4()}"},
            json={
                "channel": "POS",
                "items": [{"product_id": SAMPLE_PRODUCT_ID, "quantity": "2.000"}],
            },
        )
        assert create_ord.status_code == 201
        order_id = create_ord.json()["id"]

        wrong_amt = await client.post(
            f"{PAYMENT_BASE_URL}/api/v1/payments",
            headers={**_headers("STAFF"), "Idempotency-Key": f"qa-e2e-wrong-{uuid4()}"},
            json={
                "order_id": order_id,
                "amount": "99000.00",
                "method": "CASH",
            },
        )
        assert wrong_amt.status_code in (400, 422)

        ok_pay = await client.post(
            f"{PAYMENT_BASE_URL}/api/v1/payments",
            headers={**_headers("STAFF"), "Idempotency-Key": f"qa-e2e-ok-{uuid4()}"},
            json={"order_id": order_id, "method": "CASH"},
        )
        assert ok_pay.status_code == 201
        await client.post(
            f"{PAYMENT_BASE_URL}/api/v1/payments/{ok_pay.json()['id']}/confirm",
            headers=_headers("STAFF"),
        )

        dup_pay = await client.post(
            f"{PAYMENT_BASE_URL}/api/v1/payments",
            headers={**_headers("STAFF"), "Idempotency-Key": f"qa-e2e-dup-{uuid4()}"},
            json={"order_id": order_id, "method": "BANK_QR"},
        )
        assert dup_pay.status_code in (400, 409)


@pytest.mark.asyncio
async def test_tc05_failed_payment_callback_cancels_order(live_order_payment_services):
    """TC-05: Webhook báo FAILED -> Payment FAILED và đồng bộ hủy đơn bên Order Service."""
    async with httpx.AsyncClient(timeout=10.0) as client:
        create_ord = await client.post(
            f"{ORDER_BASE_URL}/api/v1/orders",
            headers={**_headers("CUSTOMER"), "Idempotency-Key": f"qa-e2e-fail-ord-{uuid4()}"},
            json={
                "channel": "ONLINE",
                "shipping_address_snapshot": "45 Lê Lợi, Q.1, TP.HCM",
                "items": [{"product_id": SAMPLE_PRODUCT_ID, "quantity": "1.000"}],
            },
        )
        assert create_ord.status_code == 201
        order_id = create_ord.json()["id"]

        create_pay = await client.post(
            f"{PAYMENT_BASE_URL}/api/v1/payments",
            headers={**_headers("CUSTOMER"), "Idempotency-Key": f"qa-e2e-fail-pay-{uuid4()}"},
            json={"order_id": order_id, "method": "MOMO_MOCK"},
        )
        assert create_pay.status_code == 201
        payment_id = create_pay.json()["id"]

        cb_fail = await client.post(
            f"{PAYMENT_BASE_URL}/api/v1/payments/callback",
            headers={"X-Internal-Key": INTERNAL_KEY},
            json={
                "payment_id": payment_id,
                "provider_event_id": f"EVT-FAIL-{uuid4()}",
                "status": "FAILED",
                "reason": "Khách hủy giao dịch trên ví",
            },
        )
        assert cb_fail.status_code == 200
        assert cb_fail.json()["status"] == "FAILED"

        ord_after = await client.get(
            f"{ORDER_BASE_URL}/api/v1/orders/{order_id}",
            headers=_headers("STAFF"),
        )
        assert ord_after.status_code == 200
        assert ord_after.json()["payment_status"] == "FAILED"
        assert ord_after.json()["status"] == "CANCELLED"


@pytest.mark.asyncio
async def test_tc06_refund_rbac_and_full_refund_sync(live_order_payment_services):
    """TC-06: STAFF bị chặn hoàn tiền (403); MANAGER hoàn tiền toàn phần đồng bộ Order REFUNDED."""
    async with httpx.AsyncClient(timeout=10.0) as client:
        create_ord = await client.post(
            f"{ORDER_BASE_URL}/api/v1/orders",
            headers={**_headers("STAFF"), "Idempotency-Key": f"qa-e2e-ref-ord-{uuid4()}"},
            json={
                "channel": "POS",
                "items": [{"product_id": SAMPLE_PRODUCT_ID, "quantity": "2.000"}],
            },
        )
        assert create_ord.status_code == 201
        order_id = create_ord.json()["id"]

        create_pay = await client.post(
            f"{PAYMENT_BASE_URL}/api/v1/payments",
            headers={**_headers("STAFF"), "Idempotency-Key": f"qa-e2e-ref-pay-{uuid4()}"},
            json={"order_id": order_id, "method": "CASH"},
        )
        assert create_pay.status_code == 201
        payment_id = create_pay.json()["id"]

        await client.post(
            f"{PAYMENT_BASE_URL}/api/v1/payments/{payment_id}/confirm",
            headers=_headers("STAFF"),
        )

        staff_refund = await client.post(
            f"{PAYMENT_BASE_URL}/api/v1/payments/{payment_id}/refund",
            headers={**_headers("STAFF"), "Idempotency-Key": f"qa-e2e-ref-deny-{uuid4()}"},
            json={"amount": "150000.00", "reason": "Thử hoàn tiền bằng quyền STAFF"},
        )
        assert staff_refund.status_code == 403

        mgr_refund = await client.post(
            f"{PAYMENT_BASE_URL}/api/v1/payments/{payment_id}/refund",
            headers={**_headers("MANAGER"), "Idempotency-Key": f"qa-e2e-ref-ok-{uuid4()}"},
            json={
                "amount": "150000.00",
                "reason": "Khách trả hàng do trái cây bị dập khi giao",
            },
        )
        assert mgr_refund.status_code == 201
        assert mgr_refund.json()["status"] == "SUCCEEDED"

        ord_after = await client.get(
            f"{ORDER_BASE_URL}/api/v1/orders/{order_id}",
            headers=_headers("MANAGER"),
        )
        assert ord_after.status_code == 200
        assert ord_after.json()["payment_status"] == "REFUNDED"


@pytest.mark.asyncio
async def test_tc07_healthchecks_and_customers_crud(live_order_payment_services):
    """TC-07: Kiểm tra /health của 2 service & CRUD khách hàng, địa chỉ, trùng SĐT (409)."""
    async with httpx.AsyncClient(timeout=10.0) as client:
        h_ord = await client.get(f"{ORDER_BASE_URL}/api/v1/orders/health")
        assert h_ord.status_code == 200
        h_pay = await client.get(f"{PAYMENT_BASE_URL}/api/v1/payments/health")
        assert h_pay.status_code == 200

        c_resp = await client.post(
            f"{ORDER_BASE_URL}/api/v1/customers",
            headers=_headers("STAFF"),
            json={
                "full_name": "Lê Thị Kiểm Thử",
                "phone": "0988777666",
                "email": "qa_customer@fruitstore.vn",
            },
        )
        assert c_resp.status_code == 201
        cust_id = c_resp.json()["id"]

        dup_resp = await client.post(
            f"{ORDER_BASE_URL}/api/v1/customers",
            headers=_headers("STAFF"),
            json={"full_name": "Khách Trùng SĐT QA", "phone": "0988777666"},
        )
        assert dup_resp.status_code == 409
        assert dup_resp.json()["code"] == "PHONE_ALREADY_EXISTS"

        addr_resp = await client.post(
            f"{ORDER_BASE_URL}/api/v1/customers/{cust_id}/addresses",
            headers=_headers("STAFF"),
            json={
                "recipient_name": "Lê Thị Kiểm Thử",
                "recipient_phone": "0988777666",
                "address_line": "88 Nguyễn Tất Thành",
                "city": "Quy Nhơn",
                "is_default": True,
            },
        )
        assert addr_resp.status_code == 201


@pytest.mark.asyncio
async def test_tc08_sprint2_rbac_matrix_enforcement(live_order_payment_services):
    """TC-08: Kiểm chứng ma trận phân quyền RBAC Mục 5 hợp đồng DTO (WAREHOUSE, CUSTOMER, STAFF)."""
    async with httpx.AsyncClient(timeout=10.0) as client:
        # WAREHOUSE bị chặn ở cả Order và Payment (403)
        wh_ord = await client.get(
            f"{ORDER_BASE_URL}/api/v1/orders", headers=_headers("WAREHOUSE")
        )
        assert wh_ord.status_code == 403

        wh_pay = await client.get(
            f"{PAYMENT_BASE_URL}/api/v1/payments", headers=_headers("WAREHOUSE")
        )
        assert wh_pay.status_code == 403

        # CUSTOMER không được tạo đơn kênh POS (403) và không được xem danh sách Payment (403)
        cust_pos = await client.post(
            f"{ORDER_BASE_URL}/api/v1/orders",
            headers={**_headers("CUSTOMER"), "Idempotency-Key": f"qa-e2e-rbac-{uuid4()}"},
            json={
                "channel": "POS",
                "items": [{"product_id": SAMPLE_PRODUCT_ID, "quantity": "1.000"}],
            },
        )
        assert cust_pos.status_code == 403

        cust_pay = await client.get(
            f"{PAYMENT_BASE_URL}/api/v1/payments", headers=_headers("CUSTOMER")
        )
        assert cust_pay.status_code == 403

        # STAFF không được gọi API vận hành expire-overdue (403)
        staff_exp = await client.post(
            f"{ORDER_BASE_URL}/api/v1/orders/expire-overdue",
            headers=_headers("STAFF"),
        )
        assert staff_exp.status_code == 403


@pytest.mark.asyncio
async def test_tc09_manager_expire_overdue_orders_endpoint(live_order_payment_services):
    """TC-09: Quyền MANAGER gọi POST /orders/expire-overdue trả về cấu trúc hợp lệ (200)."""
    async with httpx.AsyncClient(timeout=10.0) as client:
        resp = await client.post(
            f"{ORDER_BASE_URL}/api/v1/orders/expire-overdue",
            headers=_headers("MANAGER"),
        )
        assert resp.status_code == 200
        body = resp.json()
        assert "expired_count" in body
        assert "expired_order_ids" in body


@pytest.mark.asyncio
async def test_tc10_gateway_routing_and_internal_route_block():
    """TC-10: Kiểm tra qua API Gateway (:8000) & xác nhận chặn route /internal/* (403)."""
    async with httpx.AsyncClient(base_url=GATEWAY_URL, timeout=10.0) as client:
        try:
            h_ord = await client.get("/api/v1/orders/health")
        except httpx.ConnectError:
            pytest.skip(f"Gateway chưa chạy tại {GATEWAY_URL} — bỏ qua khi chạy offline")

        assert h_ord.status_code == 200
        h_pay = await client.get("/api/v1/payments/health")
        assert h_pay.status_code == 200

        # Gateway bắt buộc chặn route nội bộ /internal/* từ bên ngoài (403)
        blocked_internal = await client.get(
            "/api/v1/orders/internal/11111111-1111-1111-1111-111111111111",
            headers={"X-Internal-Key": INTERNAL_KEY},
        )
        assert blocked_internal.status_code == 403

        # Truy cập /api/v1/orders không có JWT -> 401
        unauth_orders = await client.get("/api/v1/orders")
        assert unauth_orders.status_code == 401
