"""Unit tests cho PAYMENT_WINDOW_CLOSED và hoàn tiền khi thanh toán đến muộn (Payment Service)."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal
import hashlib
import hmac
import json
import time
from typing import Any, Dict, List
from uuid import UUID, uuid4

from httpx import ASGITransport, AsyncClient
import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.api.v1.payments import get_order_client
from app.core.config import settings
from app.db.base import Base
from app.db.session import get_db
from app.main import app as payment_app
import app.models as _payment_models  # noqa: F401

MANAGER_HEADERS = {
    "X-Internal-Key": settings.INTERNAL_API_KEY,
    "X-User-Id": str(uuid4()),
    "X-User-Role": "MANAGER",
}
CUSTOMER_ID = str(uuid4())
CUSTOMER_HEADERS = {
    "X-Internal-Key": settings.INTERNAL_API_KEY,
    "X-User-Id": CUSTOMER_ID,
    "X-User-Role": "CUSTOMER",
}


class _FakeOrderClient:
    def __init__(self) -> None:
        self.orders: Dict[str, Dict[str, Any]] = {}
        self.mark_paid_response: Dict[str, Any] = {}
        self.mark_refunded_calls: List[Dict[str, Any]] = []

    async def get_order(self, order_id: UUID, request_id=None):
        return self.orders[str(order_id)]

    async def mark_paid(self, **kwargs):
        return self.mark_paid_response

    async def mark_failed(self, **kwargs):
        return {}

    async def mark_refunded(self, **kwargs):
        self.mark_refunded_calls.append(kwargs)
        return {}


@pytest_asyncio.fixture()
async def pay_env(monkeypatch: pytest.MonkeyPatch):
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", echo=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sf = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    fake_order = _FakeOrderClient()

    async def _override_db():
        async with sf() as s:
            yield s

    payment_app.dependency_overrides[get_db] = _override_db
    payment_app.dependency_overrides[get_order_client] = lambda: fake_order
    monkeypatch.setattr(settings, "SEPAY_WEBHOOK_SECRET", "test-sepay-secret")
    try:
        async with AsyncClient(
            transport=ASGITransport(app=payment_app), base_url="http://test"
        ) as client:
            yield {"client": client, "order": fake_order}
    finally:
        payment_app.dependency_overrides.clear()
        await engine.dispose()


@pytest.mark.asyncio
async def test_create_payment_blocked_after_deadline(pay_env):
    client: AsyncClient = pay_env["client"]
    oid = str(uuid4())
    pay_env["order"].orders[oid] = {
        "id": oid,
        "order_code": "ORD-CLOSED-01",
        "customer_user_id": CUSTOMER_ID,
        "status": "PENDING_PAYMENT",
        "payment_status": "UNPAID",
        "total_amount": "120000.00",
        "payment_deadline_at": (datetime.now(timezone.utc) - timedelta(seconds=10)).isoformat(),
    }
    res = await client.post(
        "/api/v1/payments",
        headers={**CUSTOMER_HEADERS, "Idempotency-Key": "pay-closed-1"},
        json={"order_id": oid, "method": "BANK_QR"},
    )
    assert res.status_code == 409
    assert res.json()["code"] == "PAYMENT_WINDOW_CLOSED"


@pytest.mark.asyncio
async def test_sepay_late_payment_creates_pending_refund_and_complete(pay_env):
    client: AsyncClient = pay_env["client"]
    oid = str(uuid4())
    pay_env["order"].orders[oid] = {
        "id": oid,
        "order_code": "ORD-LATE-099",
        "customer_user_id": CUSTOMER_ID,
        "status": "PENDING_PAYMENT",
        "payment_status": "UNPAID",
        "total_amount": "150000.00",
        "payment_deadline_at": (datetime.now(timezone.utc) + timedelta(minutes=10)).isoformat(),
    }
    cp = await client.post(
        "/api/v1/payments",
        headers={**CUSTOMER_HEADERS, "Idempotency-Key": "pay-sepay-late-1"},
        json={"order_id": oid, "method": "BANK_QR"},
    )
    assert cp.status_code == 201
    payment_id = cp.json()["id"]

    # Order service trả về REFUND_REQUIRED khi webhook SePay đến muộn
    pay_env["order"].mark_paid_response = {
        "id": oid,
        "status": "EXPIRED",
        "late_payment": {
            "case_id": str(uuid4()),
            "resolution": "REFUND_REQUIRED",
            "status": "OPEN",
        },
    }

    body_dict = {
        "id": 999111,
        "transferType": "in",
        "transferAmount": 150000,
        "content": "ORDLATE099",
        "referenceCode": "FT261225001",
    }
    raw_body = json.dumps(body_dict).encode("utf-8")
    ts = str(int(time.time()))
    sig = hmac.new(
        b"test-sepay-secret",
        f"{ts}.{raw_body.decode('utf-8')}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()

    wh = await client.post(
        "/api/v1/payments/callback/sepay",
        content=raw_body,
        headers={
            "Content-Type": "application/json",
            "X-Internal-Key": settings.INTERNAL_API_KEY,
            "X-SePay-Timestamp": ts,
            "X-SePay-Signature": f"sha256={sig}",
        },
    )
    assert wh.status_code == 200
    assert wh.json()["status"] == "SUCCEEDED"

    # Danh sách hoàn tiền PENDING
    ref_list = await client.get(
        "/api/v1/payments/refunds",
        params={"status": "PENDING"},
        headers=MANAGER_HEADERS,
    )
    assert ref_list.status_code == 200
    items = ref_list.json()["items"]
    assert len(items) == 1
    assert items[0]["payment_id"] == payment_id
    assert items[0]["order_code"] == "ORD-LATE-099"
    refund_id = items[0]["id"]

    # Xác nhận đã hoàn tiền chuyển khoản
    comp = await client.post(
        f"/api/v1/payments/refunds/{refund_id}/complete",
        headers=MANAGER_HEADERS,
        json={"bank_reference": "FT-REFUND-01", "note": "Đã chuyển trả khách"},
    )
    assert comp.status_code == 200
    assert comp.json()["status"] == "SUCCEEDED"
    assert len(pay_env["order"].mark_refunded_calls) == 1

    detail = await client.get(f"/api/v1/payments/{payment_id}", headers=MANAGER_HEADERS)
    assert detail.json()["status"] == "REFUNDED"


@pytest.mark.asyncio
async def test_mock_late_payment_auto_refunds(pay_env):
    client: AsyncClient = pay_env["client"]
    oid = str(uuid4())
    pay_env["order"].orders[oid] = {
        "id": oid,
        "order_code": "ORD-MOCK-LATE",
        "customer_user_id": CUSTOMER_ID,
        "status": "PENDING_PAYMENT",
        "payment_status": "UNPAID",
        "total_amount": "90000.00",
        "payment_deadline_at": (datetime.now(timezone.utc) + timedelta(minutes=10)).isoformat(),
    }
    cp = await client.post(
        "/api/v1/payments",
        headers={**CUSTOMER_HEADERS, "Idempotency-Key": "pay-mock-late-1"},
        json={"order_id": oid, "method": "VNPAY_MOCK"},
    )
    payment_id = cp.json()["id"]

    pay_env["order"].mark_paid_response = {
        "id": oid,
        "status": "EXPIRED",
        "late_payment": {
            "case_id": str(uuid4()),
            "resolution": "REFUND_REQUIRED",
            "status": "OPEN",
        },
    }
    cb = await client.post(
        "/api/v1/payments/callback",
        headers={"X-Internal-Key": settings.INTERNAL_API_KEY},
        json={
            "payment_id": payment_id,
            "order_id": oid,
            "status": "SUCCEEDED",
            "provider_event_id": "evt-mock-late-1",
        },
    )
    assert cb.status_code == 200
    data = cb.json()
    assert data["status"] == "REFUNDED"
    assert len(data["refunds"]) == 1
    assert data["refunds"][0]["status"] == "SUCCEEDED"
    assert len(pay_env["order"].mark_refunded_calls) == 1
