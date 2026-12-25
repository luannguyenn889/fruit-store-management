"""Unit tests cho Grace Period, Thanh toán đến muộn, Reconciliation & Reorder Preview (Order Service)."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal
import re
from typing import Any, Dict
from uuid import UUID, uuid4

import httpx
from httpx import ASGITransport, AsyncClient
import pytest
import pytest_asyncio
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import settings
from app.db.base import Base
from app.db.session import get_db
from app.main import app as order_app
from app.models.coupon import Coupon, CouponRedemption
from app.models.notification import NotificationOutbox
from app.models.order import Customer, Order
from app.models.reconciliation import PaymentReconciliationCase
from app.services.order_service import OrderService

_MANAGER_ID = str(uuid4())
_CUST_UID = str(uuid4())
_OTHER_CUST_UID = str(uuid4())


def _headers(role: str, uid: str) -> Dict[str, str]:
    return {
        "X-Internal-Key": settings.INTERNAL_API_KEY,
        "X-User-Id": uid,
        "X-User-Role": role,
    }


@pytest_asyncio.fixture()
async def late_env(monkeypatch: pytest.MonkeyPatch):
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", echo=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sf = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)

    state: Dict[str, Any] = {
        "catalog": {},
        "stock": {},
        "reservations": {},
        "force_commit_error": None,
        "reserve_ttls": [],
    }

    async def _handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if "/api/v1/catalog/products/" in path:
            pid = path.rsplit("/", 1)[-1]
            prod = state["catalog"].get(pid)
            if not prod:
                return httpx.Response(404, json={"code": "NOT_FOUND", "message": "not found"})
            return httpx.Response(200, json=prod)

        if path == "/api/v1/inventory/stock/public":
            return httpx.Response(
                200,
                json={
                    "products": [
                        {"product_id": pid, "available_quantity": str(qty)}
                        for pid, qty in state["stock"].items()
                    ]
                },
            )

        if path == "/api/v1/inventory/reservations":
            import json as _json

            body = _json.loads(request.content.decode("utf-8"))
            state["reserve_ttls"].append(body.get("ttl_minutes"))
            items = body.get("items", [])
            for item in items:
                pid = item["product_id"]
                qty = Decimal(str(item["quantity"]))
                if state["stock"].get(pid, Decimal("0")) < qty:
                    return httpx.Response(
                        400,
                        json={
                            "code": "INSUFFICIENT_STOCK",
                            "message": f"Không đủ tồn kho cho {pid}",
                            "details": {"product_id": pid},
                        },
                    )
            rid = str(uuid4())
            state["reservations"][rid] = {"status": "ACTIVE", "items": items}
            return httpx.Response(201, json={"id": rid, "status": "ACTIVE"})

        m_commit = re.match(r"^/api/v1/inventory/reservations/([^/]+)/commit$", path)
        if m_commit:
            if state["force_commit_error"]:
                code = state["force_commit_error"]
                state["force_commit_error"] = None
                return httpx.Response(400, json={"code": code, "message": code})
            rid = m_commit.group(1)
            res = state["reservations"].get(rid)
            if not res or res["status"] != "ACTIVE":
                return httpx.Response(
                    400, json={"code": "INVALID_RESERVATION_STATUS", "message": "bad"}
                )
            for item in res["items"]:
                pid = item["product_id"]
                state["stock"][pid] -= Decimal(str(item["quantity"]))
            res["status"] = "COMMITTED"
            return httpx.Response(200, json={"id": rid, "status": "COMMITTED"})

        m_rel = re.match(r"^/api/v1/inventory/reservations/([^/]+)/release$", path)
        if m_rel:
            rid = m_rel.group(1)
            res = state["reservations"].get(rid)
            if res:
                res["status"] = "RELEASED"
            return httpx.Response(200, json={"id": rid, "status": "RELEASED"})

        return httpx.Response(404, json={"code": "UNHANDLED", "message": path})

    mock_client = httpx.AsyncClient(transport=httpx.MockTransport(_handler))

    orig_init = OrderService.__init__

    def _patched_init(self, session, http_client=None):
        orig_init(self, session, http_client=http_client or mock_client)

    monkeypatch.setattr(OrderService, "__init__", _patched_init)
    monkeypatch.setattr(settings, "MANAGER_ALERT_EMAILS", "mgr@fruitstore.local")

    async def _override_db():
        async with sf() as s:
            yield s

    order_app.dependency_overrides[get_db] = _override_db
    try:
        async with AsyncClient(
            transport=ASGITransport(app=order_app), base_url="http://test"
        ) as client:
            yield {"client": client, "sf": sf, "state": state}
    finally:
        order_app.dependency_overrides.clear()
        await mock_client.aclose()
        await engine.dispose()


async def _seed_customer_product_coupon(env):
    pid = str(uuid4())
    env["state"]["catalog"][pid] = {
        "id": pid,
        "sku": "XOAI-LATE-01",
        "name": "Xoài cát Hòa Lộc",
        "unit": "kg",
        "price": "100000.00",
        "effective_price": "100000.00",
        "status": "ACTIVE",
    }
    env["state"]["stock"][pid] = Decimal("10.000")
    now = datetime.now(timezone.utc)
    async with env["sf"]() as s:
        cust = Customer(
            user_id=UUID(_CUST_UID),
            full_name="Khách Late",
            phone="0909998877",
            email="late@example.com",
            is_loyalty_member=True,
            loyalty_points=50,
            tier="STANDARD",
        )
        coupon = Coupon(
            code="LATE10K",
            name="Giảm 10k",
            discount_type="FIXED_AMOUNT",
            discount_value=Decimal("10000.00"),
            min_order_amount=Decimal("50000.00"),
            valid_from=now - timedelta(days=1),
            valid_to=now + timedelta(days=1),
            usage_limit=1,
            used_count=0,
            per_user_limit=1,
            channel="ALL",
            source_type="MANUAL",
            is_active=True,
        )
        s.add_all([cust, coupon])
        await s.commit()
    return pid


@pytest.mark.asyncio
async def test_grace_window_and_late_payment_restore_with_coupon_and_points(late_env):
    client: AsyncClient = late_env["client"]
    sf = late_env["sf"]
    pid = await _seed_customer_product_coupon(late_env)

    # Tạo đơn dùng coupon LATE10K (limit=1) và đổi 20 điểm
    create_res = await client.post(
        "/api/v1/orders",
        headers={**_headers("CUSTOMER", _CUST_UID), "Idempotency-Key": "ord-grace-1"},
        json={
            "channel": "ONLINE",
            "coupon_code": "LATE10K",
            "points_to_redeem": 20,
            "items": [{"product_id": pid, "quantity": "1.000"}],
        },
    )
    assert create_res.status_code == 201
    order = create_res.json()
    oid = order["id"]
    # TTL reservation gửi sang Inventory = 15 + 3 + 2 = 20
    assert late_env["state"]["reserve_ttls"][-1] == 20
    assert order["payment_deadline_at"] is not None
    assert order["payment_grace_until"] is not None
    dl = datetime.fromisoformat(order["payment_deadline_at"].replace("Z", "+00:00"))
    gu = datetime.fromisoformat(order["payment_grace_until"].replace("Z", "+00:00"))
    assert round((gu - dl).total_seconds()) == 180

    # Đơn 16 phút tuổi -> CHƯA bị expire (grace 3 phút)
    async with sf() as s:
        await s.execute(
            update(Order)
            .where(Order.id == UUID(oid))
            .values(created_at=datetime.now(timezone.utc) - timedelta(minutes=16))
        )
        await s.commit()

    exp1 = await client.post(
        "/api/v1/orders/expire-overdue", headers=_headers("MANAGER", _MANAGER_ID)
    )
    assert exp1.status_code == 200
    assert exp1.json()["expired_count"] == 0

    # Đơn 19 phút tuổi -> BỊ expire, nhả kho, coupon, điểm
    async with sf() as s:
        await s.execute(
            update(Order)
            .where(Order.id == UUID(oid))
            .values(created_at=datetime.now(timezone.utc) - timedelta(minutes=19))
        )
        await s.commit()

    exp2 = await client.post(
        "/api/v1/orders/expire-overdue", headers=_headers("MANAGER", _MANAGER_ID)
    )
    assert exp2.status_code == 200
    assert exp2.json()["expired_count"] == 1

    # Giả sử khách đã dùng hết 1 lượt coupon ở chỗ khác -> restore vẫn phải giữ ưu đãi & đánh dấu overshoot
    # Đồng thời giảm điểm khách từ 50 xuống 10 để kiểm tra points_shortfall=10
    async with sf() as s:
        await s.execute(update(Coupon).where(Coupon.code == "LATE10K").values(used_count=1))
        await s.execute(update(Customer).values(loyalty_points=10))
        await s.commit()

    pay_id = str(uuid4())
    mp = await client.post(
        f"/api/v1/orders/internal/{oid}/mark-paid",
        headers={"X-Internal-Key": settings.INTERNAL_API_KEY},
        json={
            "payment_id": pay_id,
            "amount": order["total_amount"],
            "method": "BANK_QR",
            "provider_transaction_id": "SEPAY-LATE-1",
        },
    )
    assert mp.status_code == 200
    restored = mp.json()
    assert restored["status"] == "PAID"
    assert restored["payment_status"] == "PAID"
    assert restored["late_payment"]["resolution"] == "RESTORED"
    assert restored["late_payment"]["status"] == "RESOLVED"
    assert restored["late_payment"]["details"]["coupon"]["coupon_overshoot"] is True
    assert restored["late_payment"]["details"]["points_reapply"]["points_shortfall"] == 10

    # Idempotent gọi lặp cùng payment_id
    mp2 = await client.post(
        f"/api/v1/orders/internal/{oid}/mark-paid",
        headers={"X-Internal-Key": settings.INTERNAL_API_KEY},
        json={
            "payment_id": pay_id,
            "amount": order["total_amount"],
            "method": "BANK_QR",
        },
    )
    assert mp2.status_code == 200
    async with sf() as s:
        cases = (await s.execute(select(PaymentReconciliationCase))).scalars().all()
        assert len(cases) == 1
        red = (
            await s.execute(
                select(CouponRedemption).where(CouponRedemption.order_id == UUID(oid))
            )
        ).scalar_one()
        assert red.status == "REDEEMED"
        outbox_types = [
            r.event_type
            for r in (await s.execute(select(NotificationOutbox))).scalars().all()
        ]
        assert "LATE_PAYMENT_RESTORED" in outbox_types


@pytest.mark.asyncio
async def test_late_payment_refund_required_for_oos_and_cancelled_and_pending_swept(late_env):
    client: AsyncClient = late_env["client"]
    sf = late_env["sf"]
    pid = await _seed_customer_product_coupon(late_env)

    # A. EXPIRED + hết hàng -> REFUND_REQUIRED + alert Manager + notification khách
    r1 = await client.post(
        "/api/v1/orders",
        headers={**_headers("CUSTOMER", _CUST_UID), "Idempotency-Key": "ord-oos-1"},
        json={"channel": "ONLINE", "items": [{"product_id": pid, "quantity": "2.000"}]},
    )
    o1 = r1.json()
    async with sf() as s:
        await s.execute(
            update(Order).where(Order.id == UUID(o1["id"])).values(status="EXPIRED")
        )
        await s.commit()
    late_env["state"]["stock"][pid] = Decimal("0.000")

    pay1 = str(uuid4())
    mp1 = await client.post(
        f"/api/v1/orders/internal/{o1['id']}/mark-paid",
        headers={"X-Internal-Key": settings.INTERNAL_API_KEY},
        json={"payment_id": pay1, "amount": o1["total_amount"], "method": "BANK_QR"},
    )
    assert mp1.status_code == 200
    assert mp1.json()["status"] == "EXPIRED"
    assert mp1.json()["late_payment"]["resolution"] == "REFUND_REQUIRED"

    # mark-refunded đóng case OPEN -> REFUNDED / RESOLVED
    mr = await client.post(
        f"/api/v1/orders/internal/{o1['id']}/mark-refunded",
        headers={"X-Internal-Key": settings.INTERNAL_API_KEY},
        json={
            "payment_id": pay1,
            "refund_id": str(uuid4()),
            "amount": o1["total_amount"],
            "reason": "Hoàn tiền chuyển khoản",
        },
    )
    assert mr.status_code == 200
    assert mr.json()["late_payment"]["resolution"] == "REFUNDED"
    assert mr.json()["late_payment"]["status"] == "RESOLVED"

    # B. CANCELLED (khách tự hủy) -> luôn REFUND_REQUIRED dù còn kho
    late_env["state"]["stock"][pid] = Decimal("10.000")
    r2 = await client.post(
        "/api/v1/orders",
        headers={**_headers("CUSTOMER", _CUST_UID), "Idempotency-Key": "ord-can-2"},
        json={"channel": "ONLINE", "items": [{"product_id": pid, "quantity": "1.000"}]},
    )
    o2 = r2.json()
    await client.post(
        f"/api/v1/orders/{o2['id']}/cancel",
        headers=_headers("CUSTOMER", _CUST_UID),
        json={"reason": "Đổi ý"},
    )
    mp2 = await client.post(
        f"/api/v1/orders/internal/{o2['id']}/mark-paid",
        headers={"X-Internal-Key": settings.INTERNAL_API_KEY},
        json={"payment_id": str(uuid4()), "amount": o2["total_amount"], "method": "BANK_QR"},
    )
    assert mp2.status_code == 200
    assert mp2.json()["status"] == "CANCELLED"
    assert mp2.json()["late_payment"]["resolution"] == "REFUND_REQUIRED"

    # Outbox có cả LATE_PAYMENT_REFUND và MANAGER_LATE_PAYMENT
    async with sf() as s:
        types = {
            r.event_type
            for r in (await s.execute(select(NotificationOutbox))).scalars().all()
        }
        assert "LATE_PAYMENT_REFUND" in types
        assert "MANAGER_LATE_PAYMENT" in types

    # C. PENDING_PAYMENT nhưng reservation đã bị sweep -> INVALID_RESERVATION_STATUS -> restore
    r3 = await client.post(
        "/api/v1/orders",
        headers={**_headers("CUSTOMER", _CUST_UID), "Idempotency-Key": "ord-swp-3"},
        json={"channel": "ONLINE", "items": [{"product_id": pid, "quantity": "1.000"}]},
    )
    o3 = r3.json()
    late_env["state"]["force_commit_error"] = "INVALID_RESERVATION_STATUS"
    mp3 = await client.post(
        f"/api/v1/orders/internal/{o3['id']}/mark-paid",
        headers={"X-Internal-Key": settings.INTERNAL_API_KEY},
        json={"payment_id": str(uuid4()), "amount": o3["total_amount"], "method": "BANK_QR"},
    )
    assert mp3.status_code == 200
    assert mp3.json()["status"] == "PAID"
    assert mp3.json()["late_payment"]["resolution"] == "RESTORED"

    # D. RBAC + list & resolve reconciliation cases
    forbid = await client.get(
        "/api/v1/orders/reconciliation-cases",
        headers=_headers("CUSTOMER", _CUST_UID),
    )
    assert forbid.status_code == 403
    cases_resp = await client.get(
        "/api/v1/orders/reconciliation-cases",
        params={"status": "OPEN"},
        headers=_headers("MANAGER", _MANAGER_ID),
    )
    assert cases_resp.status_code == 200
    open_items = cases_resp.json()["items"]
    assert len(open_items) == 1
    cid = open_items[0]["id"]
    resolved_resp = await client.post(
        f"/api/v1/orders/reconciliation-cases/{cid}/resolve",
        headers=_headers("MANAGER", _MANAGER_ID),
        json={"note": "Đã gọi điện và hoàn tiền mặt"},
    )
    assert resolved_resp.status_code == 200
    assert resolved_resp.json()["status"] == "RESOLVED"
    assert resolved_resp.json()["resolution"] == "MANUAL_RESOLVED"


@pytest.mark.asyncio
async def test_reorder_preview_flags_price_change_and_stock(late_env):
    client: AsyncClient = late_env["client"]
    pid = await _seed_customer_product_coupon(late_env)
    pid2 = str(uuid4())
    late_env["state"]["catalog"][pid2] = {
        "id": pid2,
        "sku": "NHO-02",
        "name": "Nho xanh",
        "unit": "kg",
        "price": "150000.00",
        "effective_price": "150000.00",
        "status": "ACTIVE",
    }
    late_env["state"]["stock"][pid2] = Decimal("5.000")

    cr = await client.post(
        "/api/v1/orders",
        headers={**_headers("CUSTOMER", _CUST_UID), "Idempotency-Key": "ord-ro-1"},
        json={
            "channel": "ONLINE",
            "items": [
                {"product_id": pid, "quantity": "1.000"},
                {"product_id": pid2, "quantity": "1.000"},
            ],
        },
    )
    oid = cr.json()["id"]

    # Đổi giá SP1 (sale) & hết hàng SP2
    late_env["state"]["catalog"][pid]["effective_price"] = "85000.00"
    late_env["state"]["stock"][pid2] = Decimal("0.000")

    # Khách khác bị 403
    forbid = await client.get(
        f"/api/v1/orders/{oid}/reorder-preview",
        headers=_headers("CUSTOMER", _OTHER_CUST_UID),
    )
    assert forbid.status_code == 403

    pv = await client.get(
        f"/api/v1/orders/{oid}/reorder-preview",
        headers=_headers("CUSTOMER", _CUST_UID),
    )
    assert pv.status_code == 200
    data = pv.json()
    assert data["addable_count"] == 1
    assert data["unavailable_count"] == 1
    by_pid = {i["product_id"]: i for i in data["items"]}
    assert by_pid[pid]["price_changed"] is True
    assert by_pid[pid]["current_price"] == "85000.00"
    assert by_pid[pid2]["can_add"] is False
