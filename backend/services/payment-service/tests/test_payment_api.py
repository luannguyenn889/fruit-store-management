"""
Module: tests.test_payment_api (Payment Service)
Nhiệm vụ: Kiểm thử tự động toàn diện cho Payment Service (TV3 - Sprint 2):
          1. Alembic migration `upgrade head -> downgrade -1 -> upgrade head` độc lập (NFR-M02).
          2. Kiểm tra 3 bảng trong `Base.metadata` và không dùng cột `Float` (NFR-K04).
          3. Health check `/health` & `/api/v1/payments/health` (200 / 503) + `X-Request-ID`.
          4. Chặn truy cập trực tiếp thiếu `X-Internal-Key` (`403 FORBIDDEN_DIRECT_ACCESS`).
          5. Tạo giao dịch `CASH`, `BANK_QR` (VietQR động), `VNPAY_MOCK`, `MOMO_MOCK`,
             chống trùng `Idempotency-Key`, chặn trường thẻ thật (`NFR-K06`).
          6. Confirm & Webhook Callback idempotent (`provider_event_id`, `SUCCEEDED` duy nhất,
             `FAILED` gọi Order `mark-failed` nhả kho).
          7. Hoàn tiền (`refund`): thiếu lý do `422`, vượt số thu `400`, toàn phần gọi `mark-refunded`.
          8. Ma trận RBAC (`CUSTOMER`, `STAFF`, `WAREHOUSE`, `MANAGER`, `ADMIN`).
"""

from datetime import datetime, timezone
from decimal import Decimal
import hashlib
import hmac
import json
from pathlib import Path
import time
from typing import Any, Dict, List, Optional
from uuid import UUID, uuid4

from alembic import command
from alembic.config import Config
from httpx import ASGITransport, AsyncClient
import pytest
import pytest_asyncio
from sqlalchemy import Float
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.api.v1.payments import get_order_client
from app.core.config import settings
from app.db.base import Base
from app.db.session import get_db
from app.main import app as payment_app
import app.models as _payment_models  # noqa: F401 - Nạp đầy đủ ORM models

MANAGER_ID = str(uuid4())
STAFF_ID = str(uuid4())
CUSTOMER_ID = str(uuid4())
OTHER_CUSTOMER_ID = str(uuid4())
WAREHOUSE_ID = str(uuid4())

MANAGER_HEADERS = {
    "X-Internal-Key": settings.INTERNAL_API_KEY,
    "X-User-Id": MANAGER_ID,
    "X-User-Role": "MANAGER",
}
STAFF_HEADERS = {
    "X-Internal-Key": settings.INTERNAL_API_KEY,
    "X-User-Id": STAFF_ID,
    "X-User-Role": "STAFF",
}
CUSTOMER_HEADERS = {
    "X-Internal-Key": settings.INTERNAL_API_KEY,
    "X-User-Id": CUSTOMER_ID,
    "X-User-Role": "CUSTOMER",
}
WAREHOUSE_HEADERS = {
    "X-Internal-Key": settings.INTERNAL_API_KEY,
    "X-User-Id": WAREHOUSE_ID,
    "X-User-Role": "WAREHOUSE",
}
PUBLIC_GATEWAY_HEADERS = {
    "X-Internal-Key": settings.INTERNAL_API_KEY,
}


class FakeOrderClient:
    """Mock Order Service nội bộ để kiểm thử Payment Service cô lập."""

    def __init__(self) -> None:
        self.orders: Dict[UUID, Dict[str, Any]] = {}
        self.mark_paid_calls: List[Dict[str, Any]] = []
        self.mark_failed_calls: List[Dict[str, Any]] = []
        self.mark_refunded_calls: List[Dict[str, Any]] = []

    def seed_order(
        self,
        *,
        order_id: Optional[UUID] = None,
        order_code: str = "ORD-20261210-0001",
        total_amount: str = "162500.00",
        status: str = "PENDING_PAYMENT",
        payment_status: str = "UNPAID",
        customer_user_id: Optional[str] = CUSTOMER_ID,
    ) -> UUID:
        oid = order_id or uuid4()
        self.orders[oid] = {
            "id": str(oid),
            "order_code": order_code,
            "total_amount": total_amount,
            "status": status,
            "payment_status": payment_status,
            "customer_user_id": customer_user_id,
        }
        return oid

    async def get_order(
        self, order_id: UUID, request_id: Optional[str] = None
    ) -> Dict[str, Any]:
        _ = request_id
        order = self.orders.get(order_id)
        if not order:
            from app.core.exceptions import AppError

            raise AppError(
                status_code=404,
                code="ORDER_NOT_FOUND",
                message="Không tìm thấy đơn hàng cần thanh toán.",
            )
        return order

    async def mark_paid(self, **kwargs: Any) -> None:
        self.mark_paid_calls.append(kwargs)
        order = self.orders.get(kwargs["order_id"])
        if order:
            order["status"] = "PAID"
            order["payment_status"] = "PAID"

    async def mark_failed(self, **kwargs: Any) -> None:
        self.mark_failed_calls.append(kwargs)
        order = self.orders.get(kwargs["order_id"])
        if order:
            order["status"] = "CANCELLED"
            order["payment_status"] = "FAILED"

    async def mark_refunded(self, **kwargs: Any) -> None:
        self.mark_refunded_calls.append(kwargs)
        order = self.orders.get(kwargs["order_id"])
        if order:
            order["payment_status"] = "REFUNDED"


@pytest_asyncio.fixture()
async def test_ctx(tmp_path: Path):
    """Khởi tạo DB test cô lập cho Payment Service cùng `FakeOrderClient`."""
    db_file = tmp_path / "payment_service_test.db"
    test_engine = create_async_engine(
        f"sqlite+aiosqlite:///{db_file.as_posix()}", echo=False
    )
    session_factory = async_sessionmaker(
        bind=test_engine, class_=AsyncSession, expire_on_commit=False
    )

    async with test_engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    fake_order_client = FakeOrderClient()

    async def override_get_db():
        async with session_factory() as session:
            yield session

    payment_app.dependency_overrides[get_db] = override_get_db
    payment_app.dependency_overrides[get_order_client] = lambda: fake_order_client

    transport = ASGITransport(app=payment_app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        yield client, fake_order_client

    payment_app.dependency_overrides.clear()
    await test_engine.dispose()


def test_alembic_upgrade_and_downgrade(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Kiểm tra migration `0001_init_payment` chạy `upgrade head -> downgrade -1 -> upgrade head` (NFR-M02)."""
    db_file = tmp_path / "alembic_payment_test.db"
    db_url = f"sqlite+aiosqlite:///{db_file.as_posix()}"
    monkeypatch.setattr(settings, "DATABASE_URL", db_url)

    service_root = Path(__file__).resolve().parents[1]
    alembic_cfg = Config(str(service_root / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(service_root / "alembic"))

    command.upgrade(alembic_cfg, "head")
    command.downgrade(alembic_cfg, "-1")
    command.upgrade(alembic_cfg, "head")


def test_models_schema_has_3_tables_and_no_float_columns() -> None:
    """Đảm bảo đủ 3 bảng Payment DB và tuyệt đối không dùng kiểu `Float` (NFR-K04)."""
    expected_tables = {"payments", "refunds", "payment_events"}
    assert expected_tables.issubset(set(Base.metadata.tables.keys()))

    for table_name in expected_tables:
        table = Base.metadata.tables[table_name]
        for col in table.columns:
            assert not isinstance(
                col.type, Float
            ), f"Cột {table_name}.{col.name} không được dùng Float"


@pytest.mark.asyncio
async def test_health_endpoints_and_db_unavailable() -> None:
    """Kiểm tra `/health` và `/api/v1/payments/health` trả 200 khi DB khỏe, 503 khi DB lỗi."""

    class _HealthySession:
        async def execute(self, _stmt):
            return 1

    class _BrokenSession:
        async def execute(self, _stmt):
            raise ConnectionError("PostgreSQL connection refused")

    async def _ok_db():
        yield _HealthySession()

    async def _broken_db():
        yield _BrokenSession()

    payment_app.dependency_overrides[get_db] = _ok_db
    try:
        async with AsyncClient(
            transport=ASGITransport(app=payment_app), base_url="http://testserver"
        ) as client:
            r1 = await client.get("/health", headers={"X-Request-ID": "req-pay-001"})
            assert r1.status_code == 200
            assert r1.headers.get("X-Request-ID") == "req-pay-001"
            assert r1.json() == {
                "status": "healthy",
                "service": "payment-service",
                "database": "fruitstore_payment_db",
            }

            r2 = await client.get("/api/v1/payments/health")
            assert r2.status_code == 200
            assert r2.headers.get("X-Request-ID")
    finally:
        payment_app.dependency_overrides.clear()

    payment_app.dependency_overrides[get_db] = _broken_db
    try:
        async with AsyncClient(
            transport=ASGITransport(app=payment_app), base_url="http://testserver"
        ) as client:
            r3 = await client.get("/health")
            assert r3.status_code == 503
            assert r3.json()["code"] == "DB_UNAVAILABLE"
    finally:
        payment_app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_missing_internal_key_rejected(test_ctx) -> None:
    """Thiếu hoặc sai `X-Internal-Key` bị từ chối 403 `FORBIDDEN_DIRECT_ACCESS`."""
    client, _ = test_ctx
    resp = await client.get("/api/v1/payments")
    assert resp.status_code == 403
    assert resp.json()["code"] == "FORBIDDEN_DIRECT_ACCESS"


@pytest.mark.asyncio
async def test_create_payment_idempotency_vietqr_and_no_card_fields(test_ctx) -> None:
    """
    Kiểm thử tạo giao dịch `BANK_QR`, sinh VietQR động, idempotency theo `Idempotency-Key`,
    chặn trường thẻ thật (NFR-K06), và chặn sai số tiền.
    """
    client, order_client = test_ctx
    order_id = order_client.seed_order(
        order_code="ORD-20261210-0088", total_amount="162500.00"
    )

    bad_card = await client.post(
        "/api/v1/payments",
        headers={**STAFF_HEADERS, "Idempotency-Key": "idem-bad-card"},
        json={
            "order_id": str(order_id),
            "method": "BANK_QR",
            "card_number": "4111111111111111",
        },
    )
    assert bad_card.status_code == 422

    create_resp = await client.post(
        "/api/v1/payments",
        headers={**STAFF_HEADERS, "Idempotency-Key": "pay-key-001"},
        json={
            "order_id": str(order_id),
            "method": "BANK_QR",
        },
    )
    assert create_resp.status_code == 201
    data = create_resp.json()
    assert data["order_code"] == "ORD-20261210-0088"
    assert data["amount"] == "162500.00"
    assert data["status"] == "PENDING"
    assert "img.vietqr.io" in data["qr_url"]
    assert "amount=162500" in data["qr_url"]
    assert "addInfo=ORD-20261210-0088" in data["qr_url"]
    assert data["qr_content"] == "FRUITSTORE|ORD-20261210-0088|162500.00"
    assert len(data["events"]) == 1
    assert data["events"][0]["event_type"] == "CREATED"

    replay_resp = await client.post(
        "/api/v1/payments",
        headers={**STAFF_HEADERS, "Idempotency-Key": "pay-key-001"},
        json={"order_id": str(order_id), "method": "BANK_QR"},
    )
    assert replay_resp.status_code == 201
    assert replay_resp.json()["id"] == data["id"]

    mismatch_resp = await client.post(
        "/api/v1/payments",
        headers={**STAFF_HEADERS, "Idempotency-Key": "pay-key-mismatch"},
        json={"order_id": str(order_id), "method": "CASH", "amount": "100000.00"},
    )
    assert mismatch_resp.status_code == 400
    assert mismatch_resp.json()["code"] == "AMOUNT_MISMATCH"


@pytest.mark.asyncio
async def test_confirm_payment_idempotent_and_marks_order_paid(test_ctx) -> None:
    """Xác nhận thu tiền `CASH` chuyển `SUCCEEDED`, gọi Order `mark-paid` đúng 1 lần dù confirm lặp."""
    client, order_client = test_ctx
    order_id = order_client.seed_order(
        order_code="ORD-20261210-0002", total_amount="85000.00"
    )

    create_resp = await client.post(
        "/api/v1/payments",
        headers={**STAFF_HEADERS, "Idempotency-Key": "cash-key-001"},
        json={"order_id": str(order_id), "method": "CASH"},
    )
    assert create_resp.status_code == 201
    payment_id = create_resp.json()["id"]

    confirm_1 = await client.post(
        f"/api/v1/payments/{payment_id}/confirm",
        headers=STAFF_HEADERS,
        json={"provider_transaction_id": "CASH-20261210-001"},
    )
    assert confirm_1.status_code == 200
    assert confirm_1.json()["status"] == "SUCCEEDED"
    assert confirm_1.json()["provider_transaction_id"] == "CASH-20261210-001"
    assert len(order_client.mark_paid_calls) == 1

    confirm_2 = await client.post(
        f"/api/v1/payments/{payment_id}/confirm",
        headers=STAFF_HEADERS,
        json={},
    )
    assert confirm_2.status_code == 200
    assert confirm_2.json()["status"] == "SUCCEEDED"
    assert len(order_client.mark_paid_calls) == 1


@pytest.mark.asyncio
async def test_callback_idempotency_and_failed_releases_order(test_ctx) -> None:
    """
    Kiểm thử AC-06 & AC-15:
    - Callback `SUCCEEDED` lặp cùng `provider_event_id` chỉ gọi `mark-paid` 1 lần.
    - Callback `FAILED` chuyển giao dịch `FAILED` và gọi Order `mark-failed` để nhả kho.
    """
    client, order_client = test_ctx

    order_ok = order_client.seed_order(
        order_code="ORD-20261210-0003", total_amount="120000.00"
    )
    p_ok = (
        await client.post(
            "/api/v1/payments",
            headers={**CUSTOMER_HEADERS, "Idempotency-Key": "vnpay-ok-001"},
            json={"order_id": str(order_ok), "method": "VNPAY_MOCK"},
        )
    ).json()

    cb_1 = await client.post(
        "/api/v1/payments/callback",
        headers=PUBLIC_GATEWAY_HEADERS,
        json={
            "payment_id": p_ok["id"],
            "provider_event_id": "EVT-VNPAY-001",
            "provider_transaction_id": "VNPAY-TXN-001",
            "status": "SUCCEEDED",
        },
    )
    assert cb_1.status_code == 200
    assert cb_1.json()["status"] == "SUCCEEDED"
    assert len(order_client.mark_paid_calls) == 1

    cb_2 = await client.post(
        "/api/v1/payments/callback",
        headers=PUBLIC_GATEWAY_HEADERS,
        json={
            "payment_id": p_ok["id"],
            "provider_event_id": "EVT-VNPAY-001",
            "provider_transaction_id": "VNPAY-TXN-001",
            "status": "SUCCEEDED",
        },
    )
    assert cb_2.status_code == 200
    assert len(order_client.mark_paid_calls) == 1

    cb_fail_after_ok = await client.post(
        "/api/v1/payments/callback",
        headers=PUBLIC_GATEWAY_HEADERS,
        json={
            "payment_id": p_ok["id"],
            "provider_event_id": "EVT-VNPAY-002",
            "status": "FAILED",
        },
    )
    assert cb_fail_after_ok.status_code == 409
    assert cb_fail_after_ok.json()["code"] == "PAYMENT_ALREADY_SUCCEEDED"

    order_fail = order_client.seed_order(
        order_code="ORD-20261210-0004", total_amount="95000.00"
    )
    p_fail = (
        await client.post(
            "/api/v1/payments",
            headers={**CUSTOMER_HEADERS, "Idempotency-Key": "momo-fail-001"},
            json={"order_id": str(order_fail), "method": "MOMO_MOCK"},
        )
    ).json()

    cb_fail = await client.post(
        "/api/v1/payments/callback",
        headers=PUBLIC_GATEWAY_HEADERS,
        json={
            "order_id": str(order_fail),
            "provider_event_id": "EVT-MOMO-FAIL-001",
            "provider_transaction_id": "MOMO-TXN-FAIL-001",
            "status": "FAILED",
            "reason": "Khách hủy trên ví MoMo",
        },
    )
    assert cb_fail.status_code == 200
    assert cb_fail.json()["status"] == "FAILED"
    assert len(order_client.mark_failed_calls) == 1
    assert order_client.mark_failed_calls[0]["order_id"] == order_fail


@pytest.mark.asyncio
async def test_refund_validation_partial_full_and_rbac(test_ctx) -> None:
    """
    Kiểm thử hoàn tiền & RBAC:
    - STAFF / CUSTOMER / WAREHOUSE gọi refund -> 403 FORBIDDEN.
    - Giao dịch PENDING -> 400 PAYMENT_NOT_REFUNDABLE.
    - Thiếu reason -> 422 VALIDATION_ERROR.
    - Hoàn vượt số tiền -> 400 REFUND_EXCEEDS_PAID.
    - Hoàn toàn phần -> chuyển payment `REFUNDED` và gọi Order `mark-refunded`.
    """
    client, order_client = test_ctx
    order_id = order_client.seed_order(
        order_code="ORD-20261210-0005", total_amount="100000.00"
    )

    p = (
        await client.post(
            "/api/v1/payments",
            headers={**STAFF_HEADERS, "Idempotency-Key": "pay-refund-001"},
            json={"order_id": str(order_id), "method": "CASH"},
        )
    ).json()
    payment_id = p["id"]

    not_paid_refund = await client.post(
        f"/api/v1/payments/{payment_id}/refund",
        headers={**MANAGER_HEADERS, "Idempotency-Key": "ref-not-paid"},
        json={"amount": "10000.00", "reason": "Test chưa thu tiền"},
    )
    assert not_paid_refund.status_code == 400
    assert not_paid_refund.json()["code"] == "PAYMENT_NOT_REFUNDABLE"

    await client.post(
        f"/api/v1/payments/{payment_id}/confirm",
        headers=STAFF_HEADERS,
        json={},
    )

    for forbidden_headers in (STAFF_HEADERS, CUSTOMER_HEADERS, WAREHOUSE_HEADERS):
        r_forbidden = await client.post(
            f"/api/v1/payments/{payment_id}/refund",
            headers={**forbidden_headers, "Idempotency-Key": f"ref-{uuid4()}"},
            json={"amount": "10000.00", "reason": "Không đủ quyền"},
        )
        assert r_forbidden.status_code == 403

    bad_reason = await client.post(
        f"/api/v1/payments/{payment_id}/refund",
        headers={**MANAGER_HEADERS, "Idempotency-Key": "ref-empty-reason"},
        json={"amount": "10000.00", "reason": "   "},
    )
    assert bad_reason.status_code == 422

    ref_part = await client.post(
        f"/api/v1/payments/{payment_id}/refund",
        headers={**MANAGER_HEADERS, "Idempotency-Key": "ref-part-1"},
        json={"amount": "40000.00", "reason": "Trái cây dập một phần"},
    )
    assert ref_part.status_code == 201
    assert ref_part.json()["amount"] == "40000.00"
    assert len(order_client.mark_refunded_calls) == 0

    ref_part_replay = await client.post(
        f"/api/v1/payments/{payment_id}/refund",
        headers={**MANAGER_HEADERS, "Idempotency-Key": "ref-part-1"},
        json={"amount": "40000.00", "reason": "Trái cây dập một phần"},
    )
    assert ref_part_replay.status_code == 201
    assert ref_part_replay.json()["id"] == ref_part.json()["id"]

    ref_exceed = await client.post(
        f"/api/v1/payments/{payment_id}/refund",
        headers={**MANAGER_HEADERS, "Idempotency-Key": "ref-exceed"},
        json={"amount": "70000.00", "reason": "Hoàn vượt"},
    )
    assert ref_exceed.status_code == 400
    assert ref_exceed.json()["code"] == "REFUND_EXCEEDS_PAID"

    ref_full = await client.post(
        f"/api/v1/payments/{payment_id}/refund",
        headers={**MANAGER_HEADERS, "Idempotency-Key": "ref-part-2"},
        json={"amount": "60000.00", "reason": "Hoàn phần còn lại"},
    )
    assert ref_full.status_code == 201
    assert len(order_client.mark_refunded_calls) == 1

    detail = await client.get(
        f"/api/v1/payments/{payment_id}", headers=STAFF_HEADERS
    )
    assert detail.status_code == 200
    assert detail.json()["status"] == "REFUNDED"
    assert len(detail.json()["refunds"]) == 2


@pytest.mark.asyncio
async def test_list_detail_events_and_read_rbac(test_ctx) -> None:
    """Kiểm thử tra cứu danh sách, lọc, xem events và phân quyền đọc."""
    client, order_client = test_ctx
    order_id = order_client.seed_order(
        order_code="ORD-20261210-0099", total_amount="50000.00"
    )
    created = (
        await client.post(
            "/api/v1/payments",
            headers={**STAFF_HEADERS, "Idempotency-Key": "list-test-001"},
            json={"order_id": str(order_id), "method": "CASH"},
        )
    ).json()
    payment_id = created["id"]

    for forbidden in (CUSTOMER_HEADERS, WAREHOUSE_HEADERS):
        r = await client.get("/api/v1/payments", headers=forbidden)
        assert r.status_code == 403

    other_customer_headers = {
        "X-Internal-Key": settings.INTERNAL_API_KEY,
        "X-User-Id": OTHER_CUSTOMER_ID,
        "X-User-Role": "CUSTOMER",
    }
    r_other = await client.post(
        "/api/v1/payments",
        headers={**other_customer_headers, "Idempotency-Key": "other-cust-001"},
        json={"order_id": str(order_id), "method": "BANK_QR"},
    )
    assert r_other.status_code == 403

    list_resp = await client.get(
        "/api/v1/payments?q=0099&method=CASH&status=PENDING",
        headers=STAFF_HEADERS,
    )
    assert list_resp.status_code == 200
    body = list_resp.json()
    assert body["total"] == 1
    assert body["items"][0]["id"] == payment_id

    events_resp = await client.get(
        f"/api/v1/payments/{payment_id}/events",
        headers=STAFF_HEADERS,
    )
    assert events_resp.status_code == 200
    assert len(events_resp.json()) == 1
    assert events_resp.json()[0]["event_type"] == "CREATED"


@pytest.mark.asyncio
async def test_sepay_webhook_hmac_verification_and_idempotency(
    test_ctx,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Kiểm thử webhook SePay: verify HMAC-SHA256, khớp order_code mất dấu gạch, idempotent."""
    client, order_client = test_ctx
    monkeypatch.setattr(settings, "SEPAY_WEBHOOK_SECRET", "whsec_test_secret_123")

    order_id = order_client.seed_order(
        order_code="ORD-2026-8888",
        total_amount="125000.00",
        customer_user_id=CUSTOMER_ID,
    )
    created = (
        await client.post(
            "/api/v1/payments",
            headers={**STAFF_HEADERS, "Idempotency-Key": "sepay-test-001"},
            json={"order_id": str(order_id), "method": "BANK_QR"},
        )
    ).json()
    payment_id = created["id"]

    sepay_payload = {
        "id": 998877,
        "gateway": "MBBank",
        "transactionDate": "2026-12-15 07:55:00",
        "accountNumber": "0123456789",
        "content": "MBVCB.123456.ORD20268888.CT",
        "transferType": "in",
        "transferAmount": 125000,
        "referenceCode": "FT2634912345",
    }
    raw_body = json.dumps(sepay_payload, separators=(",", ":")).encode("utf-8")
    ts = str(int(time.time()))
    sig_hex = hmac.new(
        b"whsec_test_secret_123",
        f"{ts}.{raw_body.decode('utf-8')}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()

    bad_resp = await client.post(
        "/api/v1/payments/callback/sepay",
        headers={
            **PUBLIC_GATEWAY_HEADERS,
            "Content-Type": "application/json",
            "X-SePay-Timestamp": ts,
            "X-SePay-Signature": "sha256=deadbeef",
        },
        content=raw_body,
    )
    assert bad_resp.status_code == 401

    ok_resp = await client.post(
        "/api/v1/payments/callback/sepay",
        headers={
            **PUBLIC_GATEWAY_HEADERS,
            "Content-Type": "application/json",
            "X-SePay-Timestamp": ts,
            "X-SePay-Signature": f"sha256={sig_hex}",
        },
        content=raw_body,
    )
    assert ok_resp.status_code == 200
    assert ok_resp.json()["status"] == "SUCCEEDED"
    assert ok_resp.json()["payment_id"] == payment_id
    assert len(order_client.mark_paid_calls) == 1

    dup_resp = await client.post(
        "/api/v1/payments/callback/sepay",
        headers={
            **PUBLIC_GATEWAY_HEADERS,
            "Content-Type": "application/json",
            "X-SePay-Timestamp": ts,
            "X-SePay-Signature": f"sha256={sig_hex}",
        },
        content=raw_body,
    )
    assert dup_resp.status_code == 200
    assert dup_resp.json()["duplicate"] is True
    assert len(order_client.mark_paid_calls) == 1
