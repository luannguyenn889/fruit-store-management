"""Unit tests cho giảm giá có thời hạn (Catalog Service - Task 7)."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from uuid import uuid4

from httpx import ASGITransport, AsyncClient
import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import settings
from app.db.base import Base
from app.db.session import get_db
from app.main import app
from app.models.catalog import Category, PriceHistory, Product
from sqlalchemy import select

MANAGER_HEADERS = {
    "X-Internal-Key": settings.INTERNAL_API_KEY,
    "X-User-Id": str(uuid4()),
    "X-User-Role": "MANAGER",
}


@pytest_asyncio.fixture()
async def sale_env():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", echo=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sf = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)

    async def _override_db():
        async with sf() as s:
            yield s

    app.dependency_overrides[get_db] = _override_db
    try:
        async with sf() as s:
            cat = Category(name="Trái cây nhập", slug="trai-cay-nhap", is_active=True)
            s.add(cat)
            await s.flush()
            prod = Product(
                category_id=cat.id,
                sku="SALE-APPLE-01",
                name="Táo Envy New Zealand",
                slug="tao-envy-nz",
                unit="kg",
                price=Decimal("100000.00"),
                default_shelf_life_days=7,
                storage_condition="COOL_2_8C",
                status="ACTIVE",
            )
            s.add(prod)
            await s.commit()
            prod_id = prod.id

        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            yield {"client": client, "sf": sf, "product_id": str(prod_id)}
    finally:
        app.dependency_overrides.clear()
        await engine.dispose()


@pytest.mark.asyncio
async def test_product_sale_lifecycle_and_validation(sale_env):
    client: AsyncClient = sale_env["client"]
    pid = sale_env["product_id"]
    now = datetime.now(timezone.utc)

    # Reject sale_price >= price
    bad = await client.post(
        f"/api/v1/catalog/products/{pid}/sale",
        headers=MANAGER_HEADERS,
        json={
            "sale_price": "100000.00",
            "ends_at": (now + timedelta(hours=5)).isoformat(),
            "sale_type": "MANUAL",
        },
    )
    assert bad.status_code == 422

    # Reject ends_at <= starts_at
    bad_win = await client.post(
        f"/api/v1/catalog/products/{pid}/sale",
        headers=MANAGER_HEADERS,
        json={
            "discount_percent": "20",
            "starts_at": (now + timedelta(hours=5)).isoformat(),
            "ends_at": (now + timedelta(hours=2)).isoformat(),
            "sale_type": "FLASH_SALE",
        },
    )
    assert bad_win.status_code == 422

    # Set sale by discount_percent (active window)
    ok = await client.post(
        f"/api/v1/catalog/products/{pid}/sale",
        headers=MANAGER_HEADERS,
        json={
            "discount_percent": "30",
            "starts_at": (now - timedelta(minutes=5)).isoformat(),
            "ends_at": (now + timedelta(hours=4)).isoformat(),
            "sale_type": "EXPIRY_MARKDOWN",
            "reason": "Cận date 2 ngày",
        },
    )
    assert ok.status_code == 200
    body = ok.json()
    assert body["is_on_sale"] is True
    assert body["effective_price"] == "70000.00"
    assert body["sale_type"] == "EXPIRY_MARKDOWN"

    # Filter on_sale=true
    listed = await client.get(
        "/api/v1/catalog/products",
        params={"on_sale": "true"},
        headers={"X-Internal-Key": settings.INTERNAL_API_KEY},
    )
    assert listed.status_code == 200
    assert listed.json()["total"] == 1
    assert listed.json()["items"][0]["id"] == pid

    # Delete sale clears fields and logs PriceHistory
    cleared = await client.delete(
        f"/api/v1/catalog/products/{pid}/sale", headers=MANAGER_HEADERS
    )
    assert cleared.status_code == 200
    cbody = cleared.json()
    assert cbody["is_on_sale"] is False
    assert cbody["effective_price"] == "100000.00"

    async with sale_env["sf"]() as s:
        hist = (
            await s.execute(
                select(PriceHistory).where(PriceHistory.product_id == __import__("uuid").UUID(pid))
            )
        ).scalars().all()
        assert len(hist) == 2


@pytest.mark.asyncio
async def test_future_sale_is_not_active_yet(sale_env):
    client: AsyncClient = sale_env["client"]
    pid = sale_env["product_id"]
    now = datetime.now(timezone.utc)
    res = await client.post(
        f"/api/v1/catalog/products/{pid}/sale",
        headers=MANAGER_HEADERS,
        json={
            "sale_price": "80000.00",
            "starts_at": (now + timedelta(hours=2)).isoformat(),
            "ends_at": (now + timedelta(hours=5)).isoformat(),
            "sale_type": "FLASH_SALE",
        },
    )
    assert res.status_code == 200
    data = res.json()
    assert data["is_on_sale"] is False
    assert data["effective_price"] == "100000.00"
