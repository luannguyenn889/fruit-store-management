import asyncio
from decimal import Decimal
import uuid

from sqlalchemy import select

from app.db.session import AsyncSessionLocal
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

CUSTOMERS_SEED = [
    {
        "id": CUSTOMER_1_ID,
        "user_id": uuid.uuid5(uuid.NAMESPACE_DNS, "fruitstore.user.KH-001"),
        "full_name": "Nguyễn Minh Anh",
        "phone": "0909111222",
        "email": "minhanh@example.com",
        "loyalty_points": 120,
    },
    {
        "id": CUSTOMER_2_ID,
        "user_id": None,
        "full_name": "Trần Văn Bình",
        "phone": "0909333444",
        "email": None,
        "loyalty_points": 50,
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
        await session.commit()


async def seed_orders() -> None:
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
    await seed_orders()
    print("Seeded order-service data successfully!")


if __name__ == "__main__":
    asyncio.run(main())
