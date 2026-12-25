"""Unit tests cho TTL reservation, re-reserve đơn EXPIRED, batch sweep, sắp xếp product_id & supplier lead time."""

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from uuid import uuid4

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import settings
from app.db.base import Base
from app.models.inventory import StockLot, Supplier
from app.schemas.lot import ReservationCreateRequest, ReservationItemCreate
from app.schemas.procurement import SupplierCreate, SupplierUpdate
from app.services.lot_service import LotService
from app.services.procurement_service import ProcurementService


@pytest_asyncio.fixture()
async def session_factory():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", echo=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sf = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    try:
        yield sf
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_reservation_ttl_default_custom_and_reuse_expired(session_factory):
    prod_a = uuid4()
    prod_b = uuid4()
    order_id = uuid4()
    today = date.today()

    async with session_factory() as session:
        sup = Supplier(code="NCC-TTL1", name="NCC Test TTL")
        session.add(sup)
        await session.flush()
        lot_b = StockLot(
            lot_code="LOT-B-1",
            product_id=prod_b,
            supplier_id=sup.id,
            quantity_received=Decimal("20.000"),
            quantity_remaining=Decimal("20.000"),
            quantity_reserved=Decimal("0.000"),
            unit_cost=Decimal("50000.00"),
            received_date=today,
            expiry_date=today + timedelta(days=5),
            status="AVAILABLE",
        )
        lot_a = StockLot(
            lot_code="LOT-A-1",
            product_id=prod_a,
            supplier_id=sup.id,
            quantity_received=Decimal("20.000"),
            quantity_remaining=Decimal("20.000"),
            quantity_reserved=Decimal("0.000"),
            unit_cost=Decimal("40000.00"),
            received_date=today,
            expiry_date=today + timedelta(days=5),
            status="AVAILABLE",
        )
        session.add_all([lot_b, lot_a])
        await session.commit()

    # 1. Default TTL = 20 phút và items được sắp xếp theo product_id
    assert settings.RESERVATION_TTL_MINUTES == 20
    async with session_factory() as session:
        svc = LotService(session)
        res = await svc.create_reservation(
            ReservationCreateRequest(
                order_id=order_id,
                idempotency_key="res-default-1",
                items=[
                    ReservationItemCreate(product_id=prod_b, quantity=Decimal("2.000")),
                    ReservationItemCreate(product_id=prod_a, quantity=Decimal("3.000")),
                ],
            )
        )
        item_pids = [str(i.product_id) for i in res.items]
        assert item_pids == sorted([str(prod_a), str(prod_b)])
        delta_sec = (res.expires_at - res.created_at).total_seconds()
        assert 19 * 60 <= delta_sec <= 21 * 60

    # 2. Custom ttl_minutes = 12 và sweep batch = 1
    order_2 = uuid4()
    order_3 = uuid4()
    async with session_factory() as session:
        svc = LotService(session)
        r2 = await svc.create_reservation(
            ReservationCreateRequest(
                order_id=order_2,
                idempotency_key="res-custom-2",
                ttl_minutes=12,
                items=[ReservationItemCreate(product_id=prod_a, quantity=Decimal("1.000"))],
            )
        )
        r3 = await svc.create_reservation(
            ReservationCreateRequest(
                order_id=order_3,
                idempotency_key="res-custom-3",
                ttl_minutes=12,
                items=[ReservationItemCreate(product_id=prod_a, quantity=Decimal("1.000"))],
            )
        )
        d2 = (r2.expires_at - r2.created_at).total_seconds()
        assert 11 * 60 <= d2 <= 13 * 60

        # Đẩy expires_at của cả 3 về quá khứ
        from app.models.inventory import Reservation
        from sqlalchemy import update

        past = datetime.now(timezone.utc) - timedelta(minutes=5)
        await session.execute(update(Reservation).values(expires_at=past))
        await session.commit()

        sweep1 = await svc.expire_overdue_reservations(batch_size=1)
        assert sweep1.expired_count == 1

        sweep2 = await svc.expire_overdue_reservations(batch_size=10)
        assert sweep2.expired_count == 2

    # 3. Re-reserve cùng order_id sau khi EXPIRED không gây IntegrityError
    async with session_factory() as session:
        svc = LotService(session)
        reused = await svc.create_reservation(
            ReservationCreateRequest(
                order_id=order_id,
                idempotency_key="late-pay-1",
                items=[ReservationItemCreate(product_id=prod_a, quantity=Decimal("3.000"))],
            )
        )
        assert reused.status == "ACTIVE"
        assert reused.order_id == order_id
        assert reused.idempotency_key == "late-pay-1"
        assert len(reused.items) == 1
        committed = await svc.commit_reservation(reused.id)
        assert committed.status == "COMMITTED"


@pytest.mark.asyncio
async def test_supplier_lead_time_and_cycle_days(session_factory):
    async with session_factory() as session:
        svc = ProcurementService(session)
        sup = await svc.create_supplier(
            SupplierCreate(
                code="NCC-LT1",
                name="Nhà vườn Đà Lạt",
                lead_time_days=3,
                order_cycle_days=5,
            )
        )
        assert sup.lead_time_days == 3
        assert sup.order_cycle_days == 5

        updated = await svc.update_supplier(
            sup.id, SupplierUpdate(lead_time_days=2, order_cycle_days=4)
        )
        assert updated.lead_time_days == 2
        assert updated.order_cycle_days == 4
