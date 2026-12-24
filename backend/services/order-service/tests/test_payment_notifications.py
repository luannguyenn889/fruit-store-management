"""
Module: tests.test_payment_notifications (Order Service)
Nhiệm vụ: Kiểm thử Transactional Outbox + Worker bất đồng bộ (IN_APP + Gmail SMTP),
          idempotency theo `payment_id`, exponential backoff retry, API chuông thông báo
          cô lập theo user và luồng SSE `GET /api/v1/orders/{id}/events`.
"""

import asyncio
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
from pathlib import Path
from typing import Any, Dict, Optional
from uuid import uuid4

import httpx
from httpx import ASGITransport, AsyncClient
import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.core.config import settings
from app.db.base import Base
from app.db.session import get_db, get_session_factory
from app.main import app as order_app
from app.models.notification import Notification, NotificationOutbox
from app.services.order_event_bus import order_event_bus
from app.services.order_service import OrderService
from app.workers import notification_worker

_MANAGER_ID = str(uuid4())
_CUST_A_UID = str(uuid4())
_CUST_B_UID = str(uuid4())


def _headers(role: str = "CUSTOMER", user_id: Optional[str] = None) -> Dict[str, str]:
    return {
        "X-Internal-Key": settings.INTERNAL_API_KEY,
        "X-User-Id": user_id or _CUST_A_UID,
        "X-User-Role": role,
        "X-Request-ID": "req-notify-test",
    }


@pytest_asyncio.fixture()
async def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_file = tmp_path / "order_notify_test.db"
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{db_file.as_posix()}", echo=False
    )
    session_factory = async_sessionmaker(
        bind=engine, class_=AsyncSession, expire_on_commit=False
    )

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    catalog_products: Dict[str, Dict[str, Any]] = {}

    async def _mock_upstream(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.startswith("/api/v1/catalog/products/"):
            pid = path.rstrip("/").split("/")[-1]
            prod = catalog_products.get(pid)
            return httpx.Response(200, json=prod) if prod else httpx.Response(404)
        if path == "/api/v1/inventory/reservations":
            data = json.loads(request.read().decode("utf-8"))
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

    def _override_session_factory():
        return session_factory

    order_app.dependency_overrides[get_db] = _override_get_db
    order_app.dependency_overrides[get_session_factory] = _override_session_factory

    async with AsyncClient(
        transport=ASGITransport(app=order_app), base_url="http://testserver"
    ) as client:
        yield {
            "client": client,
            "session_factory": session_factory,
            "catalog": catalog_products,
        }

    order_app.dependency_overrides.clear()
    await mock_http_client.aclose()
    await engine.dispose()


async def _setup_customer_and_order(env_dict: dict, user_id: str, email: str | None) -> dict:
    client: AsyncClient = env_dict["client"]
    pid = str(uuid4())
    env_dict["catalog"][pid] = {
        "id": pid,
        "sku": f"SKU-{pid[:6]}",
        "name": "Nho mẫu đơn",
        "unit": "kg",
        "price": "200000.00",
        "status": "ACTIVE",
    }
    cust_resp = await client.post(
        "/api/v1/customers",
        headers=_headers("MANAGER", _MANAGER_ID),
        json={
            "full_name": "Khách Test",
            "phone": f"09{uuid4().int % 100000000:08d}",
            "email": email,
            "user_id": user_id,
            "is_loyalty_member": True,
        },
    )
    assert cust_resp.status_code == 201, cust_resp.text
    order_resp = await client.post(
        "/api/v1/orders",
        headers={**_headers("CUSTOMER", user_id), "Idempotency-Key": f"idem-{uuid4().hex}"},
        json={
            "channel": "ONLINE",
            "items": [{"product_id": pid, "quantity": "2.000"}],
        },
    )
    assert order_resp.status_code == 201, order_resp.text
    return order_resp.json()


@pytest.mark.asyncio
async def test_mark_paid_enqueues_idempotent_outbox_and_worker_delivers(
    env: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    client: AsyncClient = env["client"]
    sf = env["session_factory"]
    order = await _setup_customer_and_order(env, _CUST_A_UID, "khacha@example.com")
    payment_id = str(uuid4())

    sent_payloads = []
    monkeypatch.setattr(
        notification_worker,
        "send_payment_receipt_email",
        lambda p: sent_payloads.append(p) or True,
    )

    internal_h = {"X-Internal-Key": settings.INTERNAL_API_KEY}
    r1 = await client.post(
        f"/api/v1/orders/internal/{order['id']}/mark-paid",
        headers=internal_h,
        json={"payment_id": payment_id, "amount": order["total_amount"], "method": "BANK_QR"},
    )
    assert r1.status_code == 200
    assert r1.json()["payment_status"] == "PAID"

    # Gọi lặp cùng payment_id -> idempotent, không tạo thêm outbox
    r2 = await client.post(
        f"/api/v1/orders/internal/{order['id']}/mark-paid",
        headers=internal_h,
        json={"payment_id": payment_id, "amount": order["total_amount"], "method": "BANK_QR"},
    )
    assert r2.status_code == 200

    async with sf() as session:
        rows = (await session.execute(select(NotificationOutbox))).scalars().all()
        assert len(rows) == 2
        assert {r.channel for r in rows} == {"IN_APP", "EMAIL"}

        stats = await notification_worker.process_pending_outbox_batch(session)
        assert stats["sent"] == 2
        assert len(sent_payloads) == 1
        assert sent_payloads[0]["customer_email"] == "khacha@example.com"
        assert sent_payloads[0]["points_earned"] > 0

        # Chạy lại worker không nhân bản thông báo
        stats2 = await notification_worker.process_pending_outbox_batch(session)
        assert stats2 == {"sent": 0, "skipped": 0, "retried": 0, "failed": 0}
        notifs = (await session.execute(select(Notification))).scalars().all()
        assert len(notifs) == 1

    # Cô lập dữ liệu giữa CUSTOMER A và CUSTOMER B
    list_a = await client.get("/api/v1/notifications", headers=_headers("CUSTOMER", _CUST_A_UID))
    assert list_a.status_code == 200
    data_a = list_a.json()
    assert data_a["total"] == 1
    assert data_a["unread_count"] == 1
    notif_id = data_a["items"][0]["id"]

    list_b = await client.get("/api/v1/notifications", headers=_headers("CUSTOMER", _CUST_B_UID))
    assert list_b.json()["total"] == 0

    mark_b = await client.patch(
        f"/api/v1/notifications/{notif_id}/read",
        headers=_headers("CUSTOMER", _CUST_B_UID),
    )
    assert mark_b.status_code == 404

    mark_a = await client.patch(
        f"/api/v1/notifications/{notif_id}/read",
        headers=_headers("CUSTOMER", _CUST_A_UID),
    )
    assert mark_a.status_code == 200
    assert mark_a.json()["read"] is True

    list_a_after = await client.get("/api/v1/notifications", headers=_headers("CUSTOMER", _CUST_A_UID))
    assert list_a_after.json()["unread_count"] == 0


@pytest.mark.asyncio
async def test_outbox_email_retry_and_skip_when_smtp_unconfigured(
    env: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    client: AsyncClient = env["client"]
    sf = env["session_factory"]
    order = await _setup_customer_and_order(env, _CUST_A_UID, "retry@example.com")
    payment_id = str(uuid4())

    await client.post(
        f"/api/v1/orders/internal/{order['id']}/mark-paid",
        headers={"X-Internal-Key": settings.INTERNAL_API_KEY},
        json={"payment_id": payment_id, "amount": order["total_amount"], "method": "BANK_QR"},
    )

    def _boom(_payload: dict) -> bool:
        raise RuntimeError("SMTP temporarily down")

    monkeypatch.setattr(notification_worker, "send_payment_receipt_email", _boom)
    monkeypatch.setattr(settings, "NOTIFY_MAX_ATTEMPTS", 2)

    async with sf() as session:
        stats1 = await notification_worker.process_pending_outbox_batch(session)
        assert stats1["sent"] == 1  # IN_APP
        assert stats1["retried"] == 1  # EMAIL

        email_row = (
            await session.execute(
                select(NotificationOutbox).where(NotificationOutbox.channel == "EMAIL")
            )
        ).scalar_one()
        assert email_row.status == "PENDING"
        assert email_row.attempts == 1

        # Ép đến hạn thử lại lần 2 -> vượt NOTIFY_MAX_ATTEMPTS -> FAILED
        email_row.next_attempt_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        await session.commit()

        stats2 = await notification_worker.process_pending_outbox_batch(session)
        assert stats2["failed"] == 1
        await session.refresh(email_row)
        assert email_row.status == "FAILED"

    # Khi SMTP chưa cấu hình -> trả False -> worker đánh dấu SKIPPED
    order2 = await _setup_customer_and_order(env, _CUST_B_UID, "skip@example.com")
    await client.post(
        f"/api/v1/orders/internal/{order2['id']}/mark-paid",
        headers={"X-Internal-Key": settings.INTERNAL_API_KEY},
        json={"payment_id": str(uuid4()), "amount": order2["total_amount"], "method": "BANK_QR"},
    )
    monkeypatch.setattr(notification_worker, "send_payment_receipt_email", lambda _p: False)
    async with sf() as session:
        stats3 = await notification_worker.process_pending_outbox_batch(session)
        assert stats3["skipped"] == 1


@pytest.mark.asyncio
async def test_order_sse_returns_paid_snapshot_and_enforces_rbac(env: dict) -> None:
    client: AsyncClient = env["client"]
    order = await _setup_customer_and_order(env, _CUST_A_UID, "sse@example.com")

    # CUSTOMER B bị chặn 403
    forbidden = await client.get(
        f"/api/v1/orders/{order['id']}/events",
        headers=_headers("CUSTOMER", _CUST_B_UID),
    )
    assert forbidden.status_code == 403

    # Thanh toán xong rồi mở SSE -> nhận snapshot + order_paid rồi đóng ngay
    await client.post(
        f"/api/v1/orders/internal/{order['id']}/mark-paid",
        headers={"X-Internal-Key": settings.INTERNAL_API_KEY},
        json={"payment_id": str(uuid4()), "amount": order["total_amount"], "method": "BANK_QR"},
    )

    resp = await client.get(
        f"/api/v1/orders/{order['id']}/events",
        headers=_headers("CUSTOMER", _CUST_A_UID),
    )
    assert resp.status_code == 200
    assert "text/event-stream" in resp.headers.get("content-type", "")
    assert "event: snapshot" in resp.text
    assert "event: order_paid" in resp.text


@pytest.mark.asyncio
async def test_event_bus_delivers_live_order_paid() -> None:
    oid = uuid4()
    q = order_event_bus.subscribe(oid)
    try:
        delivered = order_event_bus.publish(
            oid, {"type": "order_paid", "order_id": str(oid)}
        )
        assert delivered == 1
        evt = await asyncio.wait_for(q.get(), timeout=1.0)
        assert evt["type"] == "order_paid"
    finally:
        order_event_bus.unsubscribe(oid, q)
