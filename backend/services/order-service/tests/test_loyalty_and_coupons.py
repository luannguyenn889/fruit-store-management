"""
Module: tests.test_loyalty_and_coupons (Order Service)
Nhiệm vụ: Kiểm thử toàn diện 2 phân hệ mới của `order-service`:
          1. Khách hàng thân thiết, chỉ tính điểm khi đồng ý tham gia thành viên
             (`is_loyalty_member = True`), sổ cái điểm (`EARN`, `REDEEM`, `BONUS`,
             `EXPIRE`, `REFUND_CLAWBACK`), xét hạng & bảo lưu 180 ngày, tri ân sinh nhật.
          2. Mã khuyến mãi (Coupon/Voucher): chặn `discount_amount` kênh ONLINE,
             4 loại mã (`PERCENT` có trần, `FIXED_AMOUNT`, `FREESHIP`, `COMBO`),
             cộng dồn ưu đãi hạng + mã, giữ/hoàn lượt nguyên tử khi cạnh tranh
             (`asyncio.gather`), vòng đời `RESERVED -> REDEEMED / RELEASED` và
             snapshot bất biến trên `orders`.
"""

import asyncio
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from uuid import UUID, uuid4

import httpx
from httpx import ASGITransport, AsyncClient
import pytest
import pytest_asyncio
from sqlalchemy import Float, select, update
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.core.config import settings
from app.db.base import Base
from app.db.session import get_db
from app.main import app as order_app
from app.models.coupon import Coupon, CouponRedemption
from app.models.loyalty import LoyaltyPointLedger
from app.models.order import Customer, Order
from app.services.order_service import OrderService

_STAFF_ID = str(uuid4())
_MANAGER_ID = str(uuid4())
_CUST_A_UID = str(uuid4())
_CUST_B_UID = str(uuid4())


def _headers(role: str = "STAFF", user_id: Optional[str] = None) -> Dict[str, str]:
    return {
        "X-Internal-Key": settings.INTERNAL_API_KEY,
        "X-User-Id": user_id or _STAFF_ID,
        "X-User-Role": role,
        "X-Request-ID": "req-loyalty-coupon-test",
    }


@pytest_asyncio.fixture()
async def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Khởi tạo DB SQLite Async cô lập + mock Catalog & Inventory Service."""
    db_file = tmp_path / "order_loyalty_coupon_test.db"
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
    inventory_lock = asyncio.Lock()

    async def _mock_upstream(request: httpx.Request) -> httpx.Response:
        if request.headers.get("x-internal-key") != settings.INTERNAL_API_KEY:
            return httpx.Response(403, json={"code": "FORBIDDEN_DIRECT_ACCESS"})

        path = request.url.path
        method = request.method.upper()

        if path.startswith("/api/v1/catalog/products/"):
            pid = path.rstrip("/").split("/")[-1]
            product = catalog_products.get(pid)
            if not product:
                return httpx.Response(404, json={"code": "PRODUCT_NOT_FOUND"})
            return httpx.Response(200, json=product)

        if path == "/api/v1/inventory/reservations" and method == "POST":
            data = json.loads(request.read().decode("utf-8"))
            idem_key = request.headers.get("idempotency-key") or data.get("idempotency_key")
            async with inventory_lock:
                if idem_key in reserve_by_idem:
                    return httpx.Response(200, json=reservations[reserve_by_idem[idem_key]])
                for item in data["items"]:
                    pid = item["product_id"]
                    qty = Decimal(str(item["quantity"]))
                    if inventory_stock.get(pid, Decimal("0.000")) < qty:
                        return httpx.Response(
                            400, json={"code": "INSUFFICIENT_STOCK", "message": "Thiếu tồn"}
                        )
                for item in data["items"]:
                    pid = item["product_id"]
                    qty = Decimal(str(item["quantity"]))
                    inventory_stock[pid] = inventory_stock.get(pid, Decimal("0.000")) - qty
                res_id = str(uuid4())
                res_obj = {
                    "id": res_id,
                    "order_id": data["order_id"],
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
                res_obj = reservations.get(res_id)
                if not res_obj:
                    return httpx.Response(404, json={"code": "RESERVATION_NOT_FOUND"})
                res_obj["status"] = "COMMITTED"
                return httpx.Response(200, json=res_obj)

        if path.startswith("/api/v1/inventory/reservations/") and path.endswith("/release"):
            res_id = path.split("/")[-2]
            async with inventory_lock:
                res_obj = reservations.get(res_id)
                if not res_obj:
                    return httpx.Response(404, json={"code": "RESERVATION_NOT_FOUND"})
                if res_obj["status"] == "ACTIVE":
                    for item in res_obj["items"]:
                        pid = item["product_id"]
                        qty = Decimal(str(item["quantity"]))
                        inventory_stock[pid] = inventory_stock.get(pid, Decimal("0.000")) + qty
                    res_obj["status"] = "RELEASED"
                return httpx.Response(200, json=res_obj)

        return httpx.Response(404, json={"code": "NOT_FOUND"})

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
            "stock": inventory_stock,
        }

    order_app.dependency_overrides.clear()
    await mock_http_client.aclose()
    await engine.dispose()


def _seed_product(env_dict: dict, sku: str, name: str, price: str, stock_qty: str = "500.000") -> str:
    pid = str(uuid4())
    env_dict["catalog"][pid] = {
        "id": pid,
        "sku": sku,
        "name": name,
        "unit": "kg",
        "price": price,
        "status": "ACTIVE",
    }
    env_dict["stock"][pid] = Decimal(stock_qty)
    return pid


# =============================================================================
# 1. KIỂM TRA METADATA 8 BẢNG & NFR-K04 (KHÔNG FLOAT)
# =============================================================================
def test_schema_contains_loyalty_and_coupon_tables_without_float():
    expected = {
        "customers",
        "customer_addresses",
        "orders",
        "order_items",
        "order_status_history",
        "loyalty_point_ledger",
        "coupons",
        "coupon_redemptions",
    }
    assert expected.issubset(set(Base.metadata.tables.keys()))
    for table_name in expected:
        for col in Base.metadata.tables[table_name].columns:
            assert not isinstance(col.type, Float), f"Cột {table_name}.{col.name} không được dùng Float"


# =============================================================================
# 2. OPT-IN MEMBERSHIP, TÍCH ĐIỂM IDEMPOTENT, XÉT HẠNG VIP & BẢO LƯU, CLAWBACK
# =============================================================================
async def test_loyalty_opt_in_only_earn_vip_tier_retention_and_refund_clawback(env):
    client: AsyncClient = env["client"]
    session_factory = env["session_factory"]
    staff_h = _headers("STAFF")
    mgr_h = _headers("MANAGER", _MANAGER_ID)
    internal_h = {"X-Internal-Key": settings.INTERNAL_API_KEY}

    cherry_id = _seed_product(env, "CHERRY-NZ", "Cherry Đỏ New Zealand", "500000.00")

    # A. Khách CHƯA đồng ý tham gia thành viên -> thanh toán KHÔNG được cộng điểm, KHÔNG lên hạng
    c_no = (
        await client.post(
            "/api/v1/customers",
            headers=staff_h,
            json={"full_name": "Khách Không Tích Điểm", "phone": "0911000001"},
        )
    ).json()
    assert c_no["is_loyalty_member"] is False

    o_no = (
        await client.post(
            "/api/v1/orders",
            headers={**staff_h, "Idempotency-Key": "optout-ord-1"},
            json={
                "channel": "POS",
                "customer_id": c_no["id"],
                "items": [{"product_id": cherry_id, "quantity": "10.000"}],
            },
        )
    ).json()
    assert Decimal(o_no["total_amount"]) == Decimal("5000000.00")

    paid_no = (
        await client.post(
            f"/api/v1/orders/internal/{o_no['id']}/mark-paid",
            headers=internal_h,
            json={"payment_id": str(uuid4()), "amount": "5000000.00", "method": "CASH"},
        )
    ).json()
    assert paid_no["points_earned"] == 0

    c_no_after = (await client.get(f"/api/v1/customers/{c_no['id']}", headers=staff_h)).json()
    assert c_no_after["loyalty_points"] == 0
    assert c_no_after["tier"] == "STANDARD"

    # B. Khách ĐỒNG Ý tham gia thành viên (`is_loyalty_member = True`)
    c_yes = (
        await client.post(
            "/api/v1/customers",
            headers=staff_h,
            json={
                "full_name": "Nguyễn Thảo VIP",
                "phone": "0911000002",
                "is_loyalty_member": True,
                "date_of_birth": "1992-05-15",
            },
        )
    ).json()
    assert c_yes["is_loyalty_member"] is True

    # Đơn 1: 52 kg x 500k = 26.000.000đ -> Tích 2600 điểm (hạng STANDARD x1.0) & nâng thẳng VIP (>= 25tr)
    o1 = (
        await client.post(
            "/api/v1/orders",
            headers={**staff_h, "Idempotency-Key": "vip-earn-1"},
            json={
                "channel": "POS",
                "customer_id": c_yes["id"],
                "items": [{"product_id": cherry_id, "quantity": "52.000"}],
            },
        )
    ).json()
    pay1_id = str(uuid4())
    mp1 = (
        await client.post(
            f"/api/v1/orders/internal/{o1['id']}/mark-paid",
            headers=internal_h,
            json={"payment_id": pay1_id, "amount": o1["total_amount"], "method": "BANK_QR"},
        )
    ).json()
    # Gọi lặp mark-paid lần 2 -> idempotent, KHÔNG cộng điểm 2 lần
    await client.post(
        f"/api/v1/orders/internal/{o1['id']}/mark-paid",
        headers=internal_h,
        json={"payment_id": pay1_id, "amount": o1["total_amount"], "method": "BANK_QR"},
    )
    assert mp1["points_earned"] == 2600

    summary = (
        await client.get(f"/api/v1/customers/{c_yes['id']}/loyalty", headers=staff_h)
    ).json()
    assert summary["tier"] == "VIP"
    assert summary["loyalty_points"] == 2600
    assert Decimal(summary["total_spent_12m"]) == Decimal("26000000.00")
    assert summary["is_tier_protected"] is True
    assert summary["benefits"]["can_preorder_seasonal"] is True

    # Đơn 2 khi đã là VIP: mua 2 kg (1.000.000đ) + ship 30k -> tự động VIP freeship + giảm 8% (80k)
    # Hàng thực trả = 920.000đ -> điểm = floor(920000 / 10000 * 1.5) = 138 điểm
    o2 = (
        await client.post(
            "/api/v1/orders",
            headers={**staff_h, "Idempotency-Key": "vip-earn-2"},
            json={
                "channel": "POS",
                "customer_id": c_yes["id"],
                "shipping_fee": "30000.00",
                "items": [{"product_id": cherry_id, "quantity": "2.000"}],
            },
        )
    ).json()
    assert Decimal(o2["shipping_fee"]) == Decimal("0.00")
    assert Decimal(o2["tier_discount_amount"]) == Decimal("80000.00")
    assert Decimal(o2["total_amount"]) == Decimal("920000.00")

    pay2_id = str(uuid4())
    mp2 = (
        await client.post(
            f"/api/v1/orders/internal/{o2['id']}/mark-paid",
            headers=internal_h,
            json={"payment_id": pay2_id, "amount": o2["total_amount"], "method": "BANK_QR"},
        )
    ).json()
    assert mp2["points_earned"] == 138

    # Hoàn tiền đơn 2 -> thu hồi 138 điểm (REFUND_CLAWBACK), số dư về lại 2600
    mr2 = await client.post(
        f"/api/v1/orders/internal/{o2['id']}/mark-refunded",
        headers=internal_h,
        json={
            "payment_id": pay2_id,
            "refund_id": str(uuid4()),
            "amount": o2["total_amount"],
            "reason": "Khách trả hàng do dập trái",
        },
    )
    assert mr2.status_code == 200
    ledger = (
        await client.get(f"/api/v1/customers/{c_yes['id']}/loyalty/ledger", headers=staff_h)
    ).json()
    assert ledger["items"][0]["entry_type"] == "REFUND_CLAWBACK"
    assert ledger["items"][0]["points_delta"] == -138
    assert ledger["items"][0]["balance_after"] == 2600

    # Kiểm tra BẢO LƯU HẠNG: lùi ngày đơn 1 quá 13 tháng (ngoài cửa sổ 12m),
    # nhưng `tier_expires_at` vẫn còn hiệu lực -> evaluate-tiers KHÔNG được hạ hạng
    async with session_factory() as s:
        await s.execute(
            update(Order)
            .where(Order.id == UUID(o1["id"]))
            .values(created_at=datetime.now(timezone.utc) - timedelta(days=400))
        )
        await s.commit()

    ev1 = (await client.post("/api/v1/loyalty/jobs/evaluate-tiers", headers=mgr_h)).json()
    assert ev1["downgraded_count"] == 0
    still_vip = (
        await client.get(f"/api/v1/customers/{c_yes['id']}/loyalty", headers=staff_h)
    ).json()
    assert still_vip["tier"] == "VIP"

    # Lùi `tier_expires_at` về quá khứ -> evaluate-tiers hạ hạng êm về STANDARD
    async with session_factory() as s:
        await s.execute(
            update(Customer)
            .where(Customer.id == UUID(c_yes["id"]))
            .values(tier_expires_at=datetime.now(timezone.utc) - timedelta(days=1))
        )
        await s.commit()

    ev2 = (await client.post("/api/v1/loyalty/jobs/evaluate-tiers", headers=mgr_h)).json()
    assert ev2["downgraded_count"] == 1
    after_down = (
        await client.get(f"/api/v1/customers/{c_yes['id']}/loyalty", headers=staff_h)
    ).json()
    assert after_down["tier"] == "STANDARD"


# =============================================================================
# 3. ĐỔI ĐIỂM (REDEEM), HOÀN ĐIỂM KHI HỦY ĐƠN, TRI ÂN SINH NHẬT & HẾT HẠN ĐIỂM
# =============================================================================
async def test_points_redeem_restore_birthday_voucher_and_point_expiry(env):
    client: AsyncClient = env["client"]
    session_factory = env["session_factory"]
    mgr_h = _headers("MANAGER", _MANAGER_ID)
    cust_a_h = _headers("CUSTOMER", _CUST_A_UID)
    cust_b_h = _headers("CUSTOMER", _CUST_B_UID)

    mango_id = _seed_product(env, "XOAI-01", "Xoài Cát Hòa Lộc", "100000.00")

    # Khách A tự đăng ký thành viên với sinh nhật cách mốc target_date 5 ngày
    target_d = date(2026, 12, 24)
    bday_dob = date(1996, 12, 29)
    enroll_a = await client.post(
        "/api/v1/customers/me/loyalty/enroll",
        headers=cust_a_h,
        json={"date_of_birth": bday_dob.isoformat()},
    )
    assert enroll_a.status_code == 200
    cid_a = enroll_a.json()["customer_id"]

    # Manager thưởng 50 điểm (BONUS) cho Khách A
    bonus_resp = await client.post(
        f"/api/v1/customers/{cid_a}/loyalty/adjust",
        headers=mgr_h,
        json={
            "entry_type": "BONUS",
            "points": 50,
            "note": "Thưởng khai trương",
            "idempotency_key": "bonus-open-a-1",
        },
    )
    assert bonus_resp.status_code == 201
    assert bonus_resp.json()["balance_after"] == 50

    # Khách A đặt đơn 2 kg (200.000đ) và quy đổi 40 điểm (-40.000đ) -> còn 10 điểm
    o_redeem = await client.post(
        "/api/v1/orders",
        headers={**cust_a_h, "Idempotency-Key": "redeem-cancel-1"},
        json={
            "channel": "ONLINE",
            "points_to_redeem": 40,
            "items": [{"product_id": mango_id, "quantity": "2.000"}],
        },
    )
    assert o_redeem.status_code == 201
    o_data = o_redeem.json()
    assert o_data["points_redeemed"] == 40
    assert Decimal(o_data["points_discount_amount"]) == Decimal("40000.00")
    assert Decimal(o_data["total_amount"]) == Decimal("160000.00")

    mid_summary = (await client.get("/api/v1/customers/me/loyalty", headers=cust_a_h)).json()
    assert mid_summary["loyalty_points"] == 10

    # Hủy đơn -> tự động hoàn lại 40 điểm về 50 điểm
    cancel_r = await client.post(
        f"/api/v1/orders/{o_data['id']}/cancel",
        headers=cust_a_h,
        json={"reason": "Đổi ý"},
    )
    assert cancel_r.status_code == 200
    after_cancel = (await client.get("/api/v1/customers/me/loyalty", headers=cust_a_h)).json()
    assert after_cancel["loyalty_points"] == 50

    # Chạy Job tri ân sinh nhật 2 lần -> chỉ phát hành 1 voucher cá nhân cho Khách A
    bday_job_1 = (
        await client.post(
            "/api/v1/loyalty/jobs/birthday-vouchers",
            headers=mgr_h,
            params={"target_date": target_d.isoformat()},
        )
    ).json()
    assert bday_job_1["granted_count"] == 1
    bday_code = bday_job_1["granted_vouchers"][0]["coupon_code"]
    assert bday_code.startswith("BDAY-2026-")

    bday_job_2 = (
        await client.post(
            "/api/v1/loyalty/jobs/birthday-vouchers",
            headers=mgr_h,
            params={"target_date": target_d.isoformat()},
        )
    ).json()
    assert bday_job_2["granted_count"] == 0

    # Khách B không được phép dùng voucher sinh nhật của Khách A -> 403
    b_try = await client.post(
        "/api/v1/orders",
        headers={**cust_b_h, "Idempotency-Key": "b-steal-bday"},
        json={
            "channel": "ONLINE",
            "coupon_code": bday_code,
            "items": [{"product_id": mango_id, "quantity": "2.000"}],
        },
    )
    assert b_try.status_code == 403
    assert b_try.json()["code"] == "COUPON_NOT_ASSIGNED_TO_CUSTOMER"

    # Khách A thấy voucher sinh nhật trong `/coupons/available`
    avail_a = (
        await client.get("/api/v1/coupons/available", headers=cust_a_h, params={"channel": "ONLINE"})
    ).json()
    assert any(c["code"] == bday_code for c in avail_a)

    # Kiểm tra job hết hạn điểm (EXPIRE)
    async with session_factory() as s:
        await s.execute(
            update(LoyaltyPointLedger)
            .where(LoyaltyPointLedger.customer_id == UUID(cid_a))
            .values(expires_at=datetime.now(timezone.utc) - timedelta(days=2))
        )
        await s.commit()

    exp_res = (await client.post("/api/v1/loyalty/jobs/expire-points", headers=mgr_h)).json()
    assert exp_res["affected_customers"] == 1
    assert exp_res["expired_points_total"] == 50
    after_exp = (await client.get("/api/v1/customers/me/loyalty", headers=cust_a_h)).json()
    assert after_exp["loyalty_points"] == 0


# =============================================================================
# 4. BẢO MẬT ONLINE, 4 LOẠI COUPON, CỘNG DỒN, CẠNH TRANH & SNAPSHOT BẤT BIẾN
# =============================================================================
async def test_online_discount_security_4_coupon_types_stacking_concurrency_and_snapshot(env):
    client: AsyncClient = env["client"]
    session_factory = env["session_factory"]
    mgr_h = _headers("MANAGER", _MANAGER_ID)
    cust_a_h = _headers("CUSTOMER", _CUST_A_UID)
    cust_b_h = _headers("CUSTOMER", _CUST_B_UID)
    internal_h = {"X-Internal-Key": settings.INTERNAL_API_KEY}

    p1 = _seed_product(env, "TAO-01", "Táo Envy", "100000.00")
    p2 = _seed_product(env, "NHO-01", "Nho Mẫu Đơn", "200000.00")

    # 1. Chặn client tự gửi discount_amount > 0 trên kênh ONLINE
    tamper = await client.post(
        "/api/v1/orders",
        headers={**cust_a_h, "Idempotency-Key": "tamper-online-1"},
        json={
            "channel": "ONLINE",
            "discount_amount": "50000.00",
            "items": [{"product_id": p1, "quantity": "2.000"}],
        },
    )
    assert tamper.status_code == 400
    assert tamper.json()["code"] == "MANUAL_DISCOUNT_NOT_ALLOWED_ONLINE"

    now = datetime.now(timezone.utc)
    v_from = (now - timedelta(days=1)).isoformat()
    v_to = (now + timedelta(days=30)).isoformat()

    # 2. Tạo 4 loại coupon: PERCENT có trần, FIXED_AMOUNT, FREESHIP, COMBO
    c_pct = (
        await client.post(
            "/api/v1/coupons",
            headers=mgr_h,
            json={
                "code": "SALE20CAP",
                "name": "Giảm 20% tối đa 50k",
                "discount_type": "PERCENT",
                "discount_value": "20.00",
                "max_discount_amount": "50000.00",
                "min_order_amount": "100000.00",
                "valid_from": v_from,
                "valid_to": v_to,
                "usage_limit": 1,
                "per_user_limit": 1,
                "channel": "ONLINE",
            },
        )
    ).json()
    assert c_pct["code"] == "SALE20CAP"

    await client.post(
        "/api/v1/coupons",
        headers=mgr_h,
        json={
            "code": "SHIPFREE",
            "name": "Freeship tối đa 25k",
            "discount_type": "FREESHIP",
            "discount_value": "25000.00",
            "min_order_amount": "100000.00",
            "valid_from": v_from,
            "valid_to": v_to,
            "channel": "ONLINE",
        },
    )

    await client.post(
        "/api/v1/coupons",
        headers=mgr_h,
        json={
            "code": "COMBOTAO",
            "name": "Combo Táo + Nho giảm 60k",
            "discount_type": "COMBO",
            "discount_value": "60000.00",
            "min_order_amount": "200000.00",
            "valid_from": v_from,
            "valid_to": v_to,
            "applicable_product_ids": [p1, p2],
            "channel": "ALL",
        },
    )

    # Kiểm tra COMBO thiếu sản phẩm -> 400 COUPON_COMBO_NOT_MET
    combo_fail = await client.post(
        "/api/v1/coupons/validate",
        headers=cust_a_h,
        json={
            "code": "COMBOTAO",
            "channel": "ONLINE",
            "items": [{"product_id": p1, "quantity": "3.000"}],
        },
    )
    assert combo_fail.status_code == 400
    assert combo_fail.json()["code"] == "COUPON_COMBO_NOT_MET"

    # Kiểm tra COMBO đủ sản phẩm -> giảm 60.000đ
    combo_ok = await client.post(
        "/api/v1/coupons/validate",
        headers=cust_a_h,
        json={
            "code": "COMBOTAO",
            "channel": "ONLINE",
            "items": [
                {"product_id": p1, "quantity": "1.000"},
                {"product_id": p2, "quantity": "1.000"},
            ],
        },
    )
    assert combo_ok.status_code == 200
    assert Decimal(combo_ok.json()["coupon_discount_amount"]) == Decimal("60000.00")

    # Kiểm tra FREESHIP: ship 30k -> giảm 25k
    ship_ok = await client.post(
        "/api/v1/coupons/validate",
        headers=cust_a_h,
        json={
            "code": "SHIPFREE",
            "channel": "ONLINE",
            "shipping_fee": "30000.00",
            "items": [{"product_id": p1, "quantity": "2.000"}],
        },
    )
    assert ship_ok.status_code == 200
    assert Decimal(ship_ok.json()["coupon_discount_amount"]) == Decimal("25000.00")
    assert Decimal(ship_ok.json()["estimated_total"]) == Decimal("205000.00")

    # 3. Cạnh tranh 1 lượt cuối cùng của SALE20CAP (`usage_limit = 1`) bằng asyncio.gather
    stock_before = env["stock"][p1]
    req_a = client.post(
        "/api/v1/orders",
        headers={**cust_a_h, "Idempotency-Key": "race-coupon-a"},
        json={
            "channel": "ONLINE",
            "coupon_code": "SALE20CAP",
            "items": [{"product_id": p1, "quantity": "4.000"}],
        },
    )
    req_b = client.post(
        "/api/v1/orders",
        headers={**cust_b_h, "Idempotency-Key": "race-coupon-b"},
        json={
            "channel": "ONLINE",
            "coupon_code": "SALE20CAP",
            "items": [{"product_id": p1, "quantity": "4.000"}],
        },
    )
    r_a, r_b = await asyncio.gather(req_a, req_b)
    statuses = sorted([r_a.status_code, r_b.status_code])
    assert statuses == [201, 409]
    winner = r_a if r_a.status_code == 201 else r_b
    loser = r_b if r_a.status_code == 201 else r_a
    winner_hdr = cust_a_h if r_a.status_code == 201 else cust_b_h
    assert loser.json()["code"] == "COUPON_USAGE_LIMIT_EXCEEDED"
    # Tồn kho chỉ bị giữ 4.000 kg của đơn thắng (đơn thua đã hoàn giữ kho)
    assert env["stock"][p1] == stock_before - Decimal("4.000")

    # 20% của 400.000đ = 80.000đ nhưng bị chặn trần max_discount_amount = 50.000đ
    w_order = winner.json()
    assert w_order["coupon_code_snapshot"] == "SALE20CAP"
    assert Decimal(w_order["coupon_discount_amount"]) == Decimal("50000.00")
    assert Decimal(w_order["total_amount"]) == Decimal("350000.00")

    # Kiểm tra redemption đang là RESERVED & used_count = 1
    c_detail = (await client.get(f"/api/v1/coupons/{c_pct['id']}", headers=mgr_h)).json()
    assert c_detail["used_count"] == 1
    assert c_detail["redemptions"][0]["status"] == "RESERVED"

    # Hủy đơn thắng -> RELEASED & hoàn used_count về 0
    await client.post(
        f"/api/v1/orders/{w_order['id']}/cancel",
        headers=winner_hdr,
        json={"reason": "Test hoàn lượt coupon"},
    )
    c_detail_after_cancel = (
        await client.get(f"/api/v1/coupons/{c_pct['id']}", headers=mgr_h)
    ).json()
    assert c_detail_after_cancel["used_count"] == 0
    assert c_detail_after_cancel["redemptions"][0]["status"] == "RELEASED"

    # 4. Nâng Khách A lên GOLD (`is_loyalty_member=True`) để kiểm tra CỘNG DỒN (5% GOLD + SALE20CAP)
    # và kiểm tra PAID -> REDEEMED + Snapshot bất biến khi sửa mã
    await client.post(
        "/api/v1/customers/me/loyalty/enroll", headers=cust_a_h, json={}
    )
    async with session_factory() as s:
        cust_a = (
            await s.execute(select(Customer).where(Customer.user_id == UUID(_CUST_A_UID)))
        ).scalar_one()
        cust_a.tier = "GOLD"
        cust_a.tier_expires_at = datetime.now(timezone.utc) + timedelta(days=180)
        await s.commit()

    # Subtotal = 400.000đ -> GOLD 5% = 20.000đ + SALE20CAP (cap 50.000đ) = 70.000đ tổng giảm
    o_stack = (
        await client.post(
            "/api/v1/orders",
            headers={**cust_a_h, "Idempotency-Key": "stack-gold-coupon"},
            json={
                "channel": "ONLINE",
                "coupon_code": "SALE20CAP",
                "items": [{"product_id": p1, "quantity": "4.000"}],
            },
        )
    ).json()
    assert Decimal(o_stack["tier_discount_amount"]) == Decimal("20000.00")
    assert Decimal(o_stack["coupon_discount_amount"]) == Decimal("50000.00")
    assert Decimal(o_stack["discount_amount"]) == Decimal("70000.00")
    assert Decimal(o_stack["total_amount"]) == Decimal("330000.00")

    # Thanh toán -> redemption chuyển REDEEMED
    await client.post(
        f"/api/v1/orders/internal/{o_stack['id']}/mark-paid",
        headers=internal_h,
        json={"payment_id": str(uuid4()), "amount": "330000.00", "method": "BANK_QR"},
    )
    c_detail_paid = (
        await client.get(f"/api/v1/coupons/{c_pct['id']}", headers=mgr_h)
    ).json()
    assert c_detail_paid["used_count"] == 1
    assert any(
        r["order_id"] == o_stack["id"] and r["status"] == "REDEEMED"
        for r in c_detail_paid["redemptions"]
    )

    # Sửa cấu hình mã SALE20CAP sau khi đơn đã tạo -> hóa đơn cũ giữ nguyên snapshot 50.000đ
    await client.patch(
        f"/api/v1/coupons/{c_pct['id']}",
        headers=mgr_h,
        json={"discount_value": "5.00", "max_discount_amount": "10000.00", "is_active": False},
    )
    old_order_reload = (
        await client.get(f"/api/v1/orders/{o_stack['id']}", headers=cust_a_h)
    ).json()
    assert old_order_reload["coupon_code_snapshot"] == "SALE20CAP"
    assert Decimal(old_order_reload["coupon_discount_amount"]) == Decimal("50000.00")
    assert Decimal(old_order_reload["discount_amount"]) == Decimal("70000.00")
    assert Decimal(old_order_reload["total_amount"]) == Decimal("330000.00")
