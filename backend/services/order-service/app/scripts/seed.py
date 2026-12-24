"""
Module: app.scripts.seed (Order Service)
Nhiệm vụ: Nạp dữ liệu mẫu idempotent cho `fruitstore_order_db` gồm Khách hàng thân thiết,
          Sổ địa chỉ, Sổ cái điểm mẫu, 5 Mã khuyến mãi đại diện đủ 4 loại và Đơn hàng mẫu.
"""

import asyncio
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import uuid

from sqlalchemy import select

from app.db.session import AsyncSessionLocal
from app.models.coupon import Coupon
from app.models.loyalty import LoyaltyPointLedger
from app.models.order import (
    Customer,
    CustomerAddress,
    Order,
    OrderItem,
    OrderStatusHistory,
)

SAMPLE_PRODUCT_1 = uuid.uuid5(uuid.NAMESPACE_DNS, "fruitstore.product.SAMPLE-001")
SAMPLE_PRODUCT_2 = uuid.uuid5(uuid.NAMESPACE_DNS, "fruitstore.product.SAMPLE-002")
SAMPLE_PRODUCT_3 = uuid.uuid5(uuid.NAMESPACE_DNS, "fruitstore.product.SAMPLE-003")

CUSTOMER_1_ID = uuid.uuid5(uuid.NAMESPACE_DNS, "fruitstore.customer.KH-001")
CUSTOMER_2_ID = uuid.uuid5(uuid.NAMESPACE_DNS, "fruitstore.customer.KH-002")

NOW_UTC = datetime.now(timezone.utc)

CUSTOMERS_SEED = [
    {
        "id": CUSTOMER_1_ID,
        "user_id": uuid.uuid5(uuid.NAMESPACE_DNS, "fruitstore.user.KH-001"),
        "full_name": "Nguyễn Minh Anh",
        "phone": "0909111222",
        "email": "minhanh@example.com",
        "is_loyalty_member": True,
        "loyalty_enrolled_at": NOW_UTC - timedelta(days=90),
        "tier": "SILVER",
        "total_spent_12m": Decimal("4200000.00"),
        "date_of_birth": date(1995, 12, 29),
        "tier_updated_at": NOW_UTC - timedelta(days=30),
        "tier_expires_at": NOW_UTC + timedelta(days=150),
        "loyalty_points": 120,
    },
    {
        "id": CUSTOMER_2_ID,
        "user_id": None,
        "full_name": "Trần Văn Bình",
        "phone": "0909333444",
        "email": None,
        "is_loyalty_member": False,
        "loyalty_enrolled_at": None,
        "tier": "STANDARD",
        "total_spent_12m": Decimal("0.00"),
        "date_of_birth": None,
        "loyalty_points": 0,
    },
]

ADDRESSES_SEED = [
    {
        "id": uuid.uuid5(uuid.NAMESPACE_DNS, "fruitstore.address.ADDR-001"),
        "customer_id": CUSTOMER_1_ID,
        "recipient_name": "Nguyễn Minh Anh",
        "recipient_phone": "0909111222",
        "address_line": "123 Nguyễn Huệ",
        "ward": "Phường Bến Nghé",
        "district": "Quận 1",
        "city": "TP. Hồ Chí Minh",
        "is_default": True,
    }
]

COUPONS_SEED = [
    {
        "id": uuid.uuid5(uuid.NAMESPACE_DNS, "fruitstore.coupon.FRESH10"),
        "code": "FRESH10",
        "name": "Giảm 10% trái cây tươi mỗi ngày",
        "description": "Giảm 10% tối đa 50.000₫ cho đơn từ 150.000₫.",
        "discount_type": "PERCENT",
        "discount_value": Decimal("10.00"),
        "max_discount_amount": Decimal("50000.00"),
        "min_order_amount": Decimal("150000.00"),
        "valid_from": NOW_UTC - timedelta(days=30),
        "valid_to": NOW_UTC + timedelta(days=180),
        "usage_limit": 200,
        "used_count": 0,
        "per_user_limit": 3,
        "eligible_tiers": None,
        "applicable_product_ids": None,
        "channel": "ALL",
        "source_type": "MANUAL",
        "is_active": True,
    },
    {
        "id": uuid.uuid5(uuid.NAMESPACE_DNS, "fruitstore.coupon.GIAM30K"),
        "code": "GIAM30K",
        "name": "Giảm trực tiếp 30.000₫ đơn Online",
        "description": "Áp dụng cho đơn đặt trực tuyến từ 200.000₫.",
        "discount_type": "FIXED_AMOUNT",
        "discount_value": Decimal("30000.00"),
        "max_discount_amount": None,
        "min_order_amount": Decimal("200000.00"),
        "valid_from": NOW_UTC - timedelta(days=15),
        "valid_to": NOW_UTC + timedelta(days=120),
        "usage_limit": 100,
        "used_count": 0,
        "per_user_limit": 2,
        "eligible_tiers": None,
        "applicable_product_ids": None,
        "channel": "ONLINE",
        "source_type": "MANUAL",
        "is_active": True,
    },
    {
        "id": uuid.uuid5(uuid.NAMESPACE_DNS, "fruitstore.coupon.FREESHIP"),
        "code": "FREESHIP",
        "name": "Miễn phí giao hàng đến 30.000₫",
        "description": "Hỗ trợ phí giao hàng cho đơn trực tuyến từ 100.000₫.",
        "discount_type": "FREESHIP",
        "discount_value": Decimal("30000.00"),
        "max_discount_amount": Decimal("30000.00"),
        "min_order_amount": Decimal("100000.00"),
        "valid_from": NOW_UTC - timedelta(days=15),
        "valid_to": NOW_UTC + timedelta(days=180),
        "usage_limit": 300,
        "used_count": 0,
        "per_user_limit": 5,
        "eligible_tiers": None,
        "applicable_product_ids": None,
        "channel": "ONLINE",
        "source_type": "MANUAL",
        "is_active": True,
    },
    {
        "id": uuid.uuid5(uuid.NAMESPACE_DNS, "fruitstore.coupon.COMBOFRUIT"),
        "code": "COMBOFRUIT",
        "name": "Combo Xoài Cát + Sầu Riêng giảm 40.000₫",
        "description": "Mua cùng lúc Xoài Cát Hòa Lộc và Sầu Riêng Ri6 được giảm ngay 40.000₫.",
        "discount_type": "COMBO",
        "discount_value": Decimal("40000.00"),
        "max_discount_amount": None,
        "min_order_amount": Decimal("150000.00"),
        "valid_from": NOW_UTC - timedelta(days=10),
        "valid_to": NOW_UTC + timedelta(days=90),
        "usage_limit": 50,
        "used_count": 0,
        "per_user_limit": 2,
        "eligible_tiers": None,
        "applicable_product_ids": [str(SAMPLE_PRODUCT_1), str(SAMPLE_PRODUCT_2)],
        "channel": "ALL",
        "source_type": "MANUAL",
        "is_active": True,
    },
    {
        "id": uuid.uuid5(uuid.NAMESPACE_DNS, "fruitstore.coupon.VIP20"),
        "code": "VIP20",
        "name": "Đặc quyền thành viên Vàng & VIP giảm 20%",
        "description": "Giảm 20% tối đa 150.000₫ dành riêng cho thành viên GOLD và VIP.",
        "discount_type": "PERCENT",
        "discount_value": Decimal("20.00"),
        "max_discount_amount": Decimal("150000.00"),
        "min_order_amount": Decimal("300000.00"),
        "valid_from": NOW_UTC - timedelta(days=10),
        "valid_to": NOW_UTC + timedelta(days=180),
        "usage_limit": 100,
        "used_count": 0,
        "per_user_limit": 3,
        "eligible_tiers": ["GOLD", "VIP"],
        "applicable_product_ids": None,
        "channel": "ALL",
        "source_type": "TIER_REWARD",
        "is_active": True,
    },
]

ORDERS_SEED = [
    {
        "order": {
            "id": uuid.uuid5(uuid.NAMESPACE_DNS, "fruitstore.order.ORD-2026-0001"),
            "order_code": "ORD-2026-0001",
            "customer_id": CUSTOMER_1_ID,
            "channel": "ONLINE",
            "status": "PAID",
            "payment_status": "PAID",
            "subtotal": Decimal("150000.00"),
            "discount_amount": Decimal("0.00"),
            "shipping_fee": Decimal("20000.00"),
            "total_amount": Decimal("170000.00"),
            "shipping_address_snapshot": "Nguyễn Minh Anh - 0909111222 - 123 Nguyễn Huệ, P. Bến Nghé, Q.1, TP.HCM",
            "note": "Giao giờ hành chính",
            "idempotency_key": "seed-order-ORD-2026-0001",
        },
        "items": [
            {
                "id": uuid.uuid5(uuid.NAMESPACE_DNS, "fruitstore.order_item.ORD-2026-0001.1"),
                "product_id": SAMPLE_PRODUCT_1,
                "product_sku_snapshot": "SKU-SAMPLE-001",
                "product_name_snapshot": "Xoài Cát Hòa Lộc",
                "unit_snapshot": "kg",
                "quantity": Decimal("2.000"),
                "unit_price_snapshot": Decimal("75000.00"),
                "line_total": Decimal("150000.00"),
            }
        ],
        "history": [
            {
                "id": uuid.uuid5(uuid.NAMESPACE_DNS, "fruitstore.order_hist.ORD-2026-0001.1"),
                "old_status": None,
                "new_status": "PENDING_PAYMENT",
                "note": "Khởi tạo đơn hàng online",
            },
            {
                "id": uuid.uuid5(uuid.NAMESPACE_DNS, "fruitstore.order_hist.ORD-2026-0001.2"),
                "old_status": "PENDING_PAYMENT",
                "new_status": "PAID",
                "note": "Đã xác nhận thanh toán thành công",
            },
        ],
    },
    {
        "order": {
            "id": uuid.uuid5(uuid.NAMESPACE_DNS, "fruitstore.order.ORD-2026-0002"),
            "order_code": "ORD-2026-0002",
            "customer_id": CUSTOMER_1_ID,
            "channel": "ONLINE",
            "status": "PENDING_PAYMENT",
            "payment_status": "UNPAID",
            "subtotal": Decimal("240000.00"),
            "discount_amount": Decimal("10000.00"),
            "shipping_fee": Decimal("0.00"),
            "total_amount": Decimal("230000.00"),
            "shipping_address_snapshot": "Nguyễn Minh Anh - 0909111222 - 123 Nguyễn Huệ, P. Bến Nghé, Q.1, TP.HCM",
            "note": "Đơn chờ thanh toán qua cổng thanh toán",
            "idempotency_key": "seed-order-ORD-2026-0002",
        },
        "items": [
            {
                "id": uuid.uuid5(uuid.NAMESPACE_DNS, "fruitstore.order_item.ORD-2026-0002.1"),
                "product_id": SAMPLE_PRODUCT_2,
                "product_sku_snapshot": "SKU-SAMPLE-002",
                "product_name_snapshot": "Sầu Riêng Ri6",
                "unit_snapshot": "kg",
                "quantity": Decimal("2.000"),
                "unit_price_snapshot": Decimal("120000.00"),
                "line_total": Decimal("240000.00"),
            }
        ],
        "history": [
            {
                "id": uuid.uuid5(uuid.NAMESPACE_DNS, "fruitstore.order_hist.ORD-2026-0002.1"),
                "old_status": None,
                "new_status": "PENDING_PAYMENT",
                "note": "Khởi tạo đơn hàng chờ thanh toán",
            }
        ],
    },
    {
        "order": {
            "id": uuid.uuid5(uuid.NAMESPACE_DNS, "fruitstore.order.ORD-2026-0003"),
            "order_code": "ORD-2026-0003",
            "customer_id": CUSTOMER_2_ID,
            "channel": "POS",
            "status": "COMPLETED",
            "payment_status": "PAID",
            "subtotal": Decimal("90000.00"),
            "discount_amount": Decimal("0.00"),
            "shipping_fee": Decimal("0.00"),
            "total_amount": Decimal("90000.00"),
            "shipping_address_snapshot": None,
            "note": "Khách mua trực tiếp tại quầy POS",
            "idempotency_key": "seed-order-ORD-2026-0003",
        },
        "items": [
            {
                "id": uuid.uuid5(uuid.NAMESPACE_DNS, "fruitstore.order_item.ORD-2026-0003.1"),
                "product_id": SAMPLE_PRODUCT_3,
                "product_sku_snapshot": "SKU-SAMPLE-003",
                "product_name_snapshot": "Bưởi Da Xanh",
                "unit_snapshot": "quả",
                "quantity": Decimal("3.000"),
                "unit_price_snapshot": Decimal("30000.00"),
                "line_total": Decimal("90000.00"),
            }
        ],
        "history": [
            {
                "id": uuid.uuid5(uuid.NAMESPACE_DNS, "fruitstore.order_hist.ORD-2026-0003.1"),
                "old_status": None,
                "new_status": "PAID",
                "note": "Thanh toán tiền mặt tại quầy POS",
            },
            {
                "id": uuid.uuid5(uuid.NAMESPACE_DNS, "fruitstore.order_hist.ORD-2026-0003.2"),
                "old_status": "PAID",
                "new_status": "COMPLETED",
                "note": "Khách đã nhận hàng tại quầy",
            },
        ],
    },
]


async def seed_customers_and_addresses() -> None:
    """Nạp khách hàng, sổ địa chỉ và bút toán sổ cái điểm mẫu (idempotent)."""
    async with AsyncSessionLocal() as session:
        for item in CUSTOMERS_SEED:
            existing = (
                await session.execute(select(Customer).where(Customer.id == item["id"]))
            ).scalar_one_or_none()
            if existing is None:
                session.add(Customer(**item))
        await session.flush()

        for addr in ADDRESSES_SEED:
            existing = (
                await session.execute(
                    select(CustomerAddress).where(CustomerAddress.id == addr["id"])
                )
            ).scalar_one_or_none()
            if existing is None:
                session.add(CustomerAddress(**addr))

        seed_ledger_key = "seed:bonus:KH-001"
        existing_ledger = (
            await session.execute(
                select(LoyaltyPointLedger).where(
                    LoyaltyPointLedger.idempotency_key == seed_ledger_key
                )
            )
        ).scalar_one_or_none()
        if existing_ledger is None:
            session.add(
                LoyaltyPointLedger(
                    id=uuid.uuid5(uuid.NAMESPACE_DNS, "fruitstore.ledger.KH-001.1"),
                    customer_id=CUSTOMER_1_ID,
                    order_id=None,
                    entry_type="BONUS",
                    points_delta=120,
                    remaining_points=120,
                    balance_after=120,
                    idempotency_key=seed_ledger_key,
                    expires_at=NOW_UTC + timedelta(days=300),
                    note="Điểm khởi tạo thành viên Bạc mẫu",
                )
            )
        await session.commit()


async def seed_coupons() -> None:
    """Nạp 5 mã khuyến mãi mẫu đủ 4 loại (idempotent theo code)."""
    async with AsyncSessionLocal() as session:
        for item in COUPONS_SEED:
            existing = (
                await session.execute(select(Coupon).where(Coupon.code == item["code"]))
            ).scalar_one_or_none()
            if existing is None:
                session.add(Coupon(**item))
        await session.commit()


async def seed_orders() -> None:
    """Nạp đơn hàng mẫu (idempotent theo order_code)."""
    async with AsyncSessionLocal() as session:
        for bundle in ORDERS_SEED:
            order_data = bundle["order"]
            existing = (
                await session.execute(
                    select(Order).where(Order.order_code == order_data["order_code"])
                )
            ).scalar_one_or_none()
            if existing is None:
                order = Order(**order_data)
                session.add(order)
                await session.flush()

                for item in bundle["items"]:
                    session.add(OrderItem(order_id=order.id, **item))
                for hist in bundle["history"]:
                    session.add(OrderStatusHistory(order_id=order.id, **hist))
        await session.commit()


async def main() -> None:
    await seed_customers_and_addresses()
    await seed_coupons()
    await seed_orders()
    print("Seeded order-service data (customers, loyalty, coupons, orders) successfully!")


if __name__ == "__main__":
    asyncio.run(main())
