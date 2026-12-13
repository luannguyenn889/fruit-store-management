import asyncio
from datetime import datetime, timezone
from decimal import Decimal
import uuid

from sqlalchemy import select

from app.db.session import AsyncSessionLocal
from app.models.payment import Payment, PaymentEvent, Refund

ORD_1_ID = uuid.uuid5(uuid.NAMESPACE_DNS, "fruitstore.order.ORD-2026-0001")
ORD_2_ID = uuid.uuid5(uuid.NAMESPACE_DNS, "fruitstore.order.ORD-2026-0002")
ORD_3_ID = uuid.uuid5(uuid.NAMESPACE_DNS, "fruitstore.order.ORD-2026-0003")

PAY_1_ID = uuid.uuid5(uuid.NAMESPACE_DNS, "fruitstore.payment.PAY-SEED-001")
PAY_2_ID = uuid.uuid5(uuid.NAMESPACE_DNS, "fruitstore.payment.PAY-SEED-002")
PAY_3_ID = uuid.uuid5(uuid.NAMESPACE_DNS, "fruitstore.payment.PAY-SEED-003")


def build_payments_seed() -> list[dict]:
    now = datetime.now(timezone.utc)
    return [
        {
            "payment": {
                "id": PAY_1_ID,
                "order_id": ORD_1_ID,
                "order_code": "ORD-2026-0001",
                "amount": Decimal("170000.00"),
                "method": "BANK_QR",
                "status": "SUCCEEDED",
                "idempotency_key": "seed-payment-PAY-001",
                "provider_transaction_id": "VCB-2026-0001",
                "paid_at": now,
            },
            "events": [
                {
                    "id": uuid.uuid5(uuid.NAMESPACE_DNS, "fruitstore.pay_event.EVT-001"),
                    "event_type": "PAYMENT_SUCCEEDED",
                    "provider_event_id": "EVT-VCB-2026-0001",
                    "raw_payload": {
                        "bank": "VCB",
                        "order_code": "ORD-2026-0001",
                        "status": "00",
                    },
                }
            ],
        },
        {
            "payment": {
                "id": PAY_2_ID,
                "order_id": ORD_2_ID,
                "order_code": "ORD-2026-0002",
                "amount": Decimal("230000.00"),
                "method": "VNPAY_MOCK",
                "status": "PENDING",
                "idempotency_key": "seed-payment-PAY-002",
                "provider_transaction_id": None,
                "paid_at": None,
            },
            "events": [
                {
                    "id": uuid.uuid5(uuid.NAMESPACE_DNS, "fruitstore.pay_event.EVT-002"),
                    "event_type": "PAYMENT_CREATED",
                    "provider_event_id": "EVT-VNPAY-INIT-002",
                    "raw_payload": {
                        "gateway": "VNPAY_MOCK",
                        "order_code": "ORD-2026-0002",
                    },
                }
            ],
        },
        {
            "payment": {
                "id": PAY_3_ID,
                "order_id": ORD_3_ID,
                "order_code": "ORD-2026-0003",
                "amount": Decimal("90000.00"),
                "method": "CASH",
                "status": "SUCCEEDED",
                "idempotency_key": "seed-payment-PAY-003",
                "provider_transaction_id": "POS-CASH-2026-0003",
                "paid_at": now,
            },
            "events": [
                {
                    "id": uuid.uuid5(uuid.NAMESPACE_DNS, "fruitstore.pay_event.EVT-003"),
                    "event_type": "CASH_CONFIRMED",
                    "provider_event_id": "EVT-POS-2026-0003",
                    "raw_payload": {
                        "channel": "POS",
                        "order_code": "ORD-2026-0003",
                    },
                }
            ],
        },
    ]


REFUNDS_SEED = [
    {
        "id": uuid.uuid5(uuid.NAMESPACE_DNS, "fruitstore.refund.REF-SEED-001"),
        "payment_id": PAY_3_ID,
        "amount": Decimal("30000.00"),
        "status": "PENDING",
        "idempotency_key": "seed-refund-REF-001",
        "reason": "Hoàn tiền 1 quả bưởi bị dập (dữ liệu mẫu QA)",
        "requested_by_user_id": None,
        "refunded_at": None,
    }
]


async def seed_payments_and_refunds() -> None:
    async with AsyncSessionLocal() as session:
        for bundle in build_payments_seed():
            pay_data = bundle["payment"]
            existing = (
                await session.execute(
                    select(Payment).where(
                        Payment.idempotency_key == pay_data["idempotency_key"]
                    )
                )
            ).scalar_one_or_none()
            if existing is None:
                payment = Payment(**pay_data)
                session.add(payment)
                await session.flush()

                for ev in bundle["events"]:
                    session.add(PaymentEvent(payment_id=payment.id, **ev))

        for ref in REFUNDS_SEED:
            existing_ref = (
                await session.execute(
                    select(Refund).where(
                        Refund.idempotency_key == ref["idempotency_key"]
                    )
                )
            ).scalar_one_or_none()
            if existing_ref is None:
                session.add(Refund(**ref))

        await session.commit()


async def main() -> None:
    await seed_payments_and_refunds()
    print("Seeded payment-service data successfully!")


if __name__ == "__main__":
    asyncio.run(main())
