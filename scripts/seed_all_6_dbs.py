"""
Script Seed tong hop 6 Database PostgreSQL (30 ngay du lieu) cho Sprint 3 (FR-H03).
- Idempotent: chay lap nhieu lan khong sinh trung du lieu.
- Khong xoa du lieu cu; doc cau hinh DB tu backend/services/*/.env (khong in mat khau).
- Khop cong thuc Read-Model cua reporting-service/app/services/sync_service.py.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import pathlib
import random
import re
import uuid
from collections import defaultdict
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Dict, List, Tuple

import asyncpg
import bcrypt

try:
    from zoneinfo import ZoneInfo

    VN_TZ = ZoneInfo("Asia/Ho_Chi_Minh")
except Exception:
    VN_TZ = timezone(timedelta(hours=7))

ROOT = pathlib.Path(__file__).resolve().parent.parent
NS = uuid.NAMESPACE_DNS

SUPPLIERS = [
    ("NCC-001", "HTX Trái Cây Tiền Giang", "0901111001", "Cái Bè, Tiền Giang"),
    ("NCC-002", "Nông Trại Đà Lạt Xanh", "0901111002", "Phường 7, Đà Lạt, Lâm Đồng"),
    ("NCC-003", "Công Ty Trái Cây Nhập Khẩu Á Châu", "0901111003", "Thủ Đức, TP. Hồ Chí Minh"),
]

# Ty le gia von so voi gia ban theo tung SKU (bien loi nhuan 28-38%)
COST_RATIO_BY_SKU = {
    "XOAI-HL-01": Decimal("0.68"),
    "TAO-FUJI-01": Decimal("0.65"),
    "CAM-SANH-01": Decimal("0.66"),
    "CHUOI-LABA-01": Decimal("0.62"),
    "HOP-DAU-01": Decimal("0.70"),
    "BUOI-DX-01": Decimal("0.64"),
}


def det_id(key: str) -> uuid.UUID:
    return uuid.uuid5(NS, f"fruitstore.s3.{key}")


def q2(val: Decimal) -> Decimal:
    return val.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def q3(val: Decimal) -> Decimal:
    return val.quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)


def load_pg_url(service_name: str) -> str:
    env_file = ROOT / "backend" / "services" / service_name / ".env"
    if not env_file.exists():
        raise FileNotFoundError(f"Thieu file .env: {env_file}")
    for line in env_file.read_text(encoding="utf-8").splitlines():
        s = line.strip()
        if s.startswith("DATABASE_URL="):
            raw = s.split("=", 1)[1].strip().strip('"').strip("'")
            return re.sub(r"^postgresql\+[a-z0-9_]+://", "postgresql://", raw)
    raise ValueError(f"Khong tim thay DATABASE_URL trong {env_file}")


async def ensure_customer_account(conn: asyncpg.Connection) -> Tuple[uuid.UUID, Dict[str, uuid.UUID]]:
    role_id = await conn.fetchval("SELECT id FROM roles WHERE code = 'CUSTOMER'")
    if role_id is None:
        raise RuntimeError("Chua co role CUSTOMER trong fruitstore_auth_db. Hay chay seed auth-service truoc.")

    cust_email = "customer@fruitstore.com"
    cust_id = await conn.fetchval("SELECT id FROM users WHERE email = $1", cust_email)
    if cust_id is None:
        cust_id = det_id("user.customer@fruitstore.com")
        raw_pw = os.environ.get("SEED_CUSTOMER_PASSWORD", "Customer@123")
        pw_hash = bcrypt.hashpw(raw_pw.encode("utf-8"), bcrypt.gensalt(rounds=12)).decode("utf-8")
        phone = "0901000005"
        if await conn.fetchval("SELECT 1 FROM users WHERE phone = $1", phone):
            phone = "0909888005"
        await conn.execute(
            """
            INSERT INTO users (id, email, phone, password_hash, full_name, status, failed_login_attempts)
            VALUES ($1, $2, $3, $4, $5, 'ACTIVE', 0)
            ON CONFLICT DO NOTHING
            """,
            cust_id,
            cust_email,
            phone,
            pw_hash,
            "Nguyễn Minh An (Khách hàng mẫu)",
        )
        cust_id = await conn.fetchval("SELECT id FROM users WHERE email = $1", cust_email)

    await conn.execute(
        """
        INSERT INTO user_roles (user_id, role_id)
        VALUES ($1, $2)
        ON CONFLICT DO NOTHING
        """,
        cust_id,
        role_id,
    )

    staff_map: Dict[str, uuid.UUID] = {}
    rows = await conn.fetch("SELECT id, email FROM users")
    for r in rows:
        staff_map[r["email"]] = r["id"]
    staff_map["__customer__"] = cust_id
    return cust_id, staff_map


async def fetch_catalog_products(conn: asyncpg.Connection) -> List[Dict[str, Any]]:
    rows = await conn.fetch(
        """
        SELECT id, sku, name, unit, price, default_shelf_life_days
        FROM products
        WHERE status = 'ACTIVE'
        ORDER BY sku
        """
    )
    if not rows:
        raise RuntimeError("Chua co san pham trong fruitstore_catalog_db. Hay chay seed catalog-service truoc.")
    return [dict(r) for r in rows]


async def seed_inventory(
    conn: asyncpg.Connection,
    products: List[Dict[str, Any]],
    today_vn: date,
    warehouse_user_id: uuid.UUID,
) -> Tuple[Dict[str, List[Dict[str, Any]]], List[Dict[str, Any]]]:
    supplier_ids: Dict[str, uuid.UUID] = {}
    for code, name, phone, addr in SUPPLIERS:
        existing = await conn.fetchval("SELECT id FROM suppliers WHERE code = $1", code)
        sid = existing or uuid.uuid5(NS, f"fruitstore.supplier.{code}")
        if existing is None:
            await conn.execute(
                """
                INSERT INTO suppliers (id, code, name, phone, address, is_active)
                VALUES ($1, $2, $3, $4, $5, TRUE)
                ON CONFLICT DO NOTHING
                """,
                sid,
                code,
                name,
                phone,
                addr,
            )
            sid = await conn.fetchval("SELECT id FROM suppliers WHERE code = $1", code)
        supplier_ids[code] = sid

    start_date = today_vn - timedelta(days=29)
    po_hist_id = det_id("po.PO-S3-HIST-001")
    po_curr_id = det_id("po.PO-S3-CURR-001")
    now_utc = datetime.now(timezone.utc)
    hist_dt = datetime.combine(start_date, time(8, 0), tzinfo=VN_TZ).astimezone(timezone.utc)

    # Tinh tong gia tri 2 phieu nhap mau
    hist_total = Decimal("0.00")
    curr_total = Decimal("0.00")
    product_cost: Dict[str, Decimal] = {}
    for p in products:
        ratio = COST_RATIO_BY_SKU.get(p["sku"], Decimal("0.65"))
        cost = q2(Decimal(str(p["price"])) * ratio)
        product_cost[p["sku"]] = cost
        hist_total += q2(Decimal("300.000") * cost)
        curr_total += q2(Decimal("80.000") * cost)

    for po_id, po_num, sup_code, total_amt, rec_at in [
        (po_hist_id, "PO-S3-HIST-001", "NCC-001", q2(hist_total), hist_dt),
        (po_curr_id, "PO-S3-CURR-001", "NCC-002", q2(curr_total), now_utc),
    ]:
        await conn.execute(
            """
            INSERT INTO purchase_orders (id, po_number, supplier_id, status, total_amount, created_by_user_id, received_at, created_at)
            VALUES ($1, $2, $3, 'RECEIVED', $4, $5, $6, $6)
            ON CONFLICT DO NOTHING
            """,
            po_id,
            po_num,
            supplier_ids[sup_code],
            total_amt,
            warehouse_user_id,
            rec_at,
        )

    rng = random.Random(20261219)
    lots_by_pid: Dict[str, List[Dict[str, Any]]] = defaultdict(list)

    for idx, p in enumerate(products):
        sku = p["sku"]
        pid = p["id"]
        shelf = max(int(p["default_shelf_life_days"]), 4)
        cost = product_cost[sku]
        sup_code = "NCC-003" if sku == "TAO-FUJI-01" else ("NCC-002" if sku in ("HOP-DAU-01", "CHUOI-LABA-01") else "NCC-001")
        sid = supplier_ids[sup_code]

        # Purchase items
        await conn.execute(
            """
            INSERT INTO purchase_items (id, purchase_order_id, product_id, quantity_ordered, quantity_received, unit_cost, expected_expiry_date)
            VALUES ($1, $2, $3, $4, $4, $5, $6)
            ON CONFLICT DO NOTHING
            """,
            det_id(f"po_item.hist.{sku}"),
            po_hist_id,
            pid,
            Decimal("300.000"),
            cost,
            start_date + timedelta(days=shelf),
        )
        await conn.execute(
            """
            INSERT INTO purchase_items (id, purchase_order_id, product_id, quantity_ordered, quantity_received, unit_cost, expected_expiry_date)
            VALUES ($1, $2, $3, $4, $4, $5, $6)
            ON CONFLICT DO NOTHING
            """,
            det_id(f"po_item.curr.{sku}"),
            po_curr_id,
            pid,
            Decimal("80.000"),
            cost,
            today_vn + timedelta(days=shelf),
        )

        # 1. Lo lich su da ban het (neo cho movement IN/SALE_OUT/WASTE trong 30 ngay)
        hist_lot_code = f"LOT-S3-{sku}-HIST"
        hist_lot_id = det_id(f"lot.{hist_lot_code}")
        await conn.execute(
            """
            INSERT INTO stock_lots (
                id, lot_code, product_id, supplier_id, purchase_order_id,
                quantity_received, quantity_remaining, quantity_reserved,
                unit_cost, received_date, expiry_date, status
            )
            VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,'DEPLETED')
            ON CONFLICT DO NOTHING
            """,
            hist_lot_id,
            hist_lot_code,
            pid,
            sid,
            po_hist_id,
            Decimal("300.000"),
            Decimal("0.000"),
            Decimal("0.000"),
            cost,
            start_date,
            start_date + timedelta(days=shelf),
        )
        await conn.execute(
            """
            INSERT INTO stock_movements (
                id, lot_id, movement_type, quantity_change, unit_cost_snapshot,
                reference_type, reference_id, idempotency_key, reason, performed_by_user_id, created_at
            )
            VALUES ($1,$2,'IN',$3,$4,'PURCHASE_ORDER',$5,$6,$7,$8,$9)
            ON CONFLICT DO NOTHING
            """,
            det_id(f"mv.in.{hist_lot_code}"),
            hist_lot_id,
            Decimal("300.000"),
            cost,
            po_hist_id,
            f"seed-s3-in-{hist_lot_code}",
            f"Nhập kho đầu kỳ 30 ngày ({sku})",
            warehouse_user_id,
            hist_dt,
        )

        # 2. Lo FRESH hien tai (BUOI-DX-01 co ton thap 5.000 de KPI low_stock hien thi)
        fresh_rem = Decimal("5.000") if sku == "BUOI-DX-01" else q3(Decimal(str(42 + idx * 8)))
        fresh_code = f"LOT-S3-{sku}-FRESH"
        fresh_id = det_id(f"lot.{fresh_code}")
        rec_date = today_vn - timedelta(days=1)
        exp_date = today_vn + timedelta(days=max(shelf, 7))
        await conn.execute(
            """
            INSERT INTO stock_lots (
                id, lot_code, product_id, supplier_id, purchase_order_id,
                quantity_received, quantity_remaining, quantity_reserved,
                unit_cost, received_date, expiry_date, status
            )
            VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,'AVAILABLE')
            ON CONFLICT DO NOTHING
            """,
            fresh_id,
            fresh_code,
            pid,
            sid,
            po_curr_id,
            Decimal("80.000"),
            fresh_rem,
            Decimal("0.000"),
            cost,
            rec_date,
            exp_date,
        )
        await conn.execute(
            """
            INSERT INTO stock_movements (
                id, lot_id, movement_type, quantity_change, unit_cost_snapshot,
                reference_type, reference_id, idempotency_key, reason, performed_by_user_id, created_at
            )
            VALUES ($1,$2,'IN',$3,$4,'PURCHASE_ORDER',$5,$6,$7,$8,$9)
            ON CONFLICT DO NOTHING
            """,
            det_id(f"mv.in.{fresh_code}"),
            fresh_id,
            Decimal("80.000"),
            cost,
            po_curr_id,
            f"seed-s3-in-{fresh_code}",
            f"Nhập lô mới còn hạn ({sku})",
            warehouse_user_id,
            datetime.combine(rec_date, time(7, 30), tzinfo=VN_TZ).astimezone(timezone.utc),
        )

        # 3. Lo NEAR_EXPIRY (<= 3 ngay) cho 3 mat hang de hong
        if sku in ("HOP-DAU-01", "CHUOI-LABA-01", "XOAI-HL-01"):
            near_rem = Decimal("6.000") if sku == "HOP-DAU-01" else Decimal("7.500")
            near_code = f"LOT-S3-{sku}-NEAR"
            near_id = det_id(f"lot.{near_code}")
            days_left = 1 if sku == "HOP-DAU-01" else 2
            await conn.execute(
                """
                INSERT INTO stock_lots (
                    id, lot_code, product_id, supplier_id, purchase_order_id,
                    quantity_received, quantity_remaining, quantity_reserved,
                    unit_cost, received_date, expiry_date, status
                )
                VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,'NEAR_EXPIRY')
                ON CONFLICT DO NOTHING
                """,
                near_id,
                near_code,
                pid,
                sid,
                po_curr_id,
                Decimal("20.000"),
                near_rem,
                Decimal("0.000"),
                cost,
                today_vn - timedelta(days=2),
                today_vn + timedelta(days=days_left),
            )

        # 4. Lo EXPIRED cho 2 mat hang nhay cam han dung
        if sku in ("HOP-DAU-01", "CHUOI-LABA-01"):
            exp_code = f"LOT-S3-{sku}-EXP"
            exp_id = det_id(f"lot.{exp_code}")
            await conn.execute(
                """
                INSERT INTO stock_lots (
                    id, lot_code, product_id, supplier_id, purchase_order_id,
                    quantity_received, quantity_remaining, quantity_reserved,
                    unit_cost, received_date, expiry_date, status
                )
                VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,'EXPIRED')
                ON CONFLICT DO NOTHING
                """,
                exp_id,
                exp_code,
                pid,
                sid,
                po_curr_id,
                Decimal("10.000"),
                Decimal("2.000"),
                Decimal("0.000"),
                cost,
                today_vn - timedelta(days=8),
                today_vn - timedelta(days=2),
            )

    # Movement hao hut 30 ngay (luon co hao hut hom nay de Dashboard co so lieu)
    wastage_targets = [
        (0, "HOP-DAU-01", "WASTE_EXPIRED", Decimal("2.000"), "Hộp dâu cận date hết hạn trưng bày"),
        (0, "CHUOI-LABA-01", "WASTE_DAMAGED", Decimal("1.500"), "Chuối dập nhẹ khi vận chuyển quầy"),
        (1, "XOAI-HL-01", "WASTE_DAMAGED", Decimal("1.800"), "Xoài bị mềm dập khi kiểm kê cuối ngày"),
        (3, "CAM-SANH-01", "WASTE_EXPIRED", Decimal("2.500"), "Cam héo quá hạn bán lẻ"),
        (5, "HOP-DAU-01", "WASTE_DAMAGED", Decimal("1.000"), "Hộp dâu hư trong quá trình phân loại"),
        (7, "CHUOI-LABA-01", "WASTE_EXPIRED", Decimal("3.000"), "Chuối chín quá mức không đạt chuẩn"),
        (10, "XOAI-HL-01", "WASTE_EXPIRED", Decimal("2.200"), "Xoài hết hạn lô đầu tuần"),
        (13, "BUOI-DX-01", "WASTE_DAMAGED", Decimal("1.000"), "Bưởi trầy vỏ rụng cuống"),
        (16, "HOP-DAU-01", "WASTE_EXPIRED", Decimal("2.000"), "Hủy lô dâu hết hạn bảo quản lạnh"),
        (19, "CAM-SANH-01", "WASTE_DAMAGED", Decimal("2.000"), "Cam dập thùng đáy pallet"),
        (22, "CHUOI-LABA-01", "WASTE_EXPIRED", Decimal("2.500"), "Chuối quá hạn tiêu thụ"),
        (25, "TAO-FUJI-01", "WASTE_DAMAGED", Decimal("1.250"), "Táo va đập khi bốc xếp"),
        (28, "XOAI-HL-01", "WASTE_DAMAGED", Decimal("1.500"), "Xoài cấn thùng khi giao hàng"),
    ]
    prod_by_sku = {p["sku"]: p for p in products}
    for offset_days, sku, mtype, qty, reason in wastage_targets:
        if sku not in prod_by_sku:
            continue
        p = prod_by_sku[sku]
        d = today_vn - timedelta(days=offset_days)
        lot_id = det_id(f"lot.LOT-S3-{sku}-HIST")
        cost = product_cost[sku]
        ts = datetime.combine(d, time(18, 15), tzinfo=VN_TZ).astimezone(timezone.utc)
        idem = f"seed-s3-waste-{d.strftime('%Y%m%d')}-{sku}-{mtype}"
        await conn.execute(
            """
            INSERT INTO stock_movements (
                id, lot_id, movement_type, quantity_change, unit_cost_snapshot,
                reference_type, reference_id, idempotency_key, reason, performed_by_user_id, created_at
            )
            VALUES ($1,$2,$3,$4,$5,'WASTAGE',NULL,$6,$7,$8,$9)
            ON CONFLICT DO NOTHING
            """,
            det_id(idem),
            lot_id,
            mtype,
            -q3(qty),
            cost,
            idem,
            reason,
            warehouse_user_id,
            ts,
        )

    # Doc lai toan bo lot va wastage S3 tu DB (bao dam idempotent khi chay lai)
    lot_rows = await conn.fetch(
        """
        SELECT id, product_id, quantity_remaining, quantity_reserved, unit_cost, expiry_date, status
        FROM stock_lots
        WHERE lot_code LIKE 'LOT-S3-%'
        """
    )
    lot_map: Dict[uuid.UUID, Dict[str, Any]] = {}
    for lr in lot_rows:
        d_lr = dict(lr)
        lot_map[d_lr["id"]] = d_lr
        lots_by_pid[str(d_lr["product_id"])].append(d_lr)

    waste_rows = await conn.fetch(
        """
        SELECT lot_id, movement_type, quantity_change, unit_cost_snapshot, created_at
        FROM stock_movements
        WHERE idempotency_key LIKE 'seed-s3-waste-%'
          AND movement_type IN ('WASTE_EXPIRED', 'WASTE_DAMAGED')
        """
    )
    wastage_records: List[Dict[str, Any]] = []
    for wr in waste_rows:
        lot = lot_map.get(wr["lot_id"])
        if not lot:
            continue
        wastage_records.append(
            {
                "product_id": str(lot["product_id"]),
                "movement_type": wr["movement_type"],
                "quantity_change": wr["quantity_change"],
                "unit_cost_snapshot": wr["unit_cost_snapshot"],
                "created_at": wr["created_at"],
            }
        )
    # Them vai movement SALE_OUT tong hop de so cai kho co du loai bien dong
    for offset in range(0, 30, 3):
        d = today_vn - timedelta(days=offset)
        p = products[offset % len(products)]
        sku = p["sku"]
        qty = Decimal("6.500") if p["unit"] == "kg" else Decimal("4.000")
        idem = f"seed-s3-saleout-{d.strftime('%Y%m%d')}-{sku}"
        await conn.execute(
            """
            INSERT INTO stock_movements (
                id, lot_id, movement_type, quantity_change, unit_cost_snapshot,
                reference_type, reference_id, idempotency_key, reason, performed_by_user_id, created_at
            )
            VALUES ($1,$2,'SALE_OUT',$3,$4,'ORDER_BATCH',NULL,$5,$6,$7,$8)
            ON CONFLICT DO NOTHING
            """,
            det_id(idem),
            det_id(f"lot.LOT-S3-{sku}-HIST"),
            -q3(qty),
            product_cost[sku],
            idem,
            f"Xuất bán lẻ tổng hợp ngày {d.strftime('%d/%m/%Y')}",
            warehouse_user_id,
            datetime.combine(d, time(20, 0), tzinfo=VN_TZ).astimezone(timezone.utc),
        )
    _ = rng
    return lots_by_pid, wastage_records


async def seed_orders_and_payments(
    ord_conn: asyncpg.Connection,
    pay_conn: asyncpg.Connection,
    products: List[Dict[str, Any]],
    staff_map: Dict[str, uuid.UUID],
    today_vn: date,
) -> Tuple[List[Dict[str, Any]], Dict[str, List[Dict[str, Any]]]]:
    cust_user_id = staff_map["__customer__"]
    staff_id = staff_map.get("staff@fruitstore.com") or staff_map.get("manager@fruitstore.com") or next(iter(staff_map.values()))
    manager_id = staff_map.get("manager@fruitstore.com") or staff_id

    # Khach hang mau 1 (gan user_id customer@fruitstore.com) & khach hang mau 2
    cust1_id = det_id("customer.s3.main")
    cust2_id = det_id("customer.s3.vip")
    await ord_conn.execute(
        """
        INSERT INTO customers (id, user_id, full_name, phone, email, loyalty_points)
        VALUES ($1,$2,'Nguyễn Minh An','0901000005','customer@fruitstore.com',180)
        ON CONFLICT DO NOTHING
        """,
        cust1_id,
        cust_user_id,
    )
    await ord_conn.execute(
        """
        INSERT INTO customers (id, user_id, full_name, phone, email, loyalty_points)
        VALUES ($1,NULL,'Trần Thị Bảo Châu','0908222333','baochau@example.com',320)
        ON CONFLICT DO NOTHING
        """,
        cust2_id,
    )
    await ord_conn.execute(
        """
        INSERT INTO customer_addresses (id, customer_id, recipient_name, recipient_phone, address_line, ward, district, city, is_default)
        VALUES ($1,$2,'Nguyễn Minh An','0901000005','128 An Dương Vương','Phường Nguyễn Văn Cừ','Quy Nhơn','Bình Định',TRUE)
        ON CONFLICT DO NOTHING
        """,
        det_id("address.s3.main"),
        cust1_id,
    )

    # Kiem tra kieu cot raw_payload trong payment_events (json hay jsonb)
    rp_type = await pay_conn.fetchval(
        """
        SELECT data_type FROM information_schema.columns
        WHERE table_schema='public' AND table_name='payment_events' AND column_name='raw_payload'
        """
    )
    json_cast = "jsonb" if rp_type == "jsonb" else "json"

    rng = random.Random(20261219)
    start_date = today_vn - timedelta(days=29)

    for day_idx in range(30):
        d = start_date + timedelta(days=day_idx)
        is_weekend = d.weekday() >= 5
        is_today = d == today_vn
        num_orders = 6 if is_today else (rng.randint(6, 8) if is_weekend else rng.randint(4, 6))

        for seq in range(1, num_orders + 1):
            order_code = f"ORD-S3-{d.strftime('%Y%m%d')}-{seq:02d}"
            order_id = det_id(f"order.{order_code}")
            idem_ord = f"seed-s3-{order_code}"

            # Dam bao hom nay luon co ca POS va ONLINE thanh cong, 1 don chiet khau
            if is_today:
                channel = "POS" if seq <= 4 else "ONLINE"
                if seq <= 5:
                    status, pay_status = ("COMPLETED" if channel == "POS" else "PAID"), "PAID"
                else:
                    status, pay_status = "EXPIRED", "UNPAID"
            else:
                channel = "POS" if rng.random() < 0.65 else "ONLINE"
                roll = rng.random()
                if day_idx in (6, 14, 22) and seq == num_orders:
                    status, pay_status = "CANCELLED", "REFUNDED"
                elif roll < 0.06:
                    status, pay_status = "CANCELLED", "UNPAID"
                elif roll < 0.09 and channel == "ONLINE":
                    status, pay_status = "EXPIRED", "UNPAID"
                else:
                    status = "COMPLETED" if channel == "POS" else rng.choice(["PAID", "PROCESSING", "COMPLETED"])
                    pay_status = "PAID"

            hour = rng.randint(8, 20)
            minute = rng.randint(0, 55)
            created_at = datetime.combine(d, time(hour, minute), tzinfo=VN_TZ).astimezone(timezone.utc)
            updated_at = created_at + timedelta(minutes=rng.randint(2, 18))

            k_items = rng.randint(1, 3)
            chosen = rng.sample(products, k=k_items)
            items_data: List[Dict[str, Any]] = []
            subtotal = Decimal("0.00")
            for idx_i, p in enumerate(chosen, start=1):
                if p["unit"] == "kg":
                    qty = Decimal(str(rng.choice(["0.500", "1.000", "1.250", "1.500", "2.000", "2.500", "3.000"])))
                else:
                    qty = Decimal(str(rng.choice(["1.000", "2.000", "3.000"])))
                unit_price = q2(Decimal(str(p["price"])))
                line_total = q2(qty * unit_price)
                subtotal += line_total
                items_data.append(
                    {
                        "id": det_id(f"order_item.{order_code}.{idx_i}"),
                        "product_id": p["id"],
                        "sku": p["sku"],
                        "name": p["name"],
                        "unit": p["unit"],
                        "qty": qty,
                        "unit_price": unit_price,
                        "line_total": line_total,
                    }
                )

            subtotal = q2(subtotal)
            discount = Decimal("20000.00") if (subtotal >= Decimal("250000.00") or (is_today and seq == 1)) else (
                Decimal("10000.00") if (subtotal >= Decimal("150000.00") and seq % 2 == 0) else Decimal("0.00")
            )
            shipping_fee = Decimal("0.00")
            total_amount = max(Decimal("0.00"), q2(subtotal - discount + shipping_fee))
            if total_amount == Decimal("0.00"):
                discount = Decimal("0.00")
                total_amount = subtotal

            cust_id = None if (channel == "POS" and seq % 2 == 0) else (cust1_id if channel == "ONLINE" else cust2_id)
            ship_snap = "Nhận tại cửa hàng (Fresh Orchard FruitStore)" if channel == "ONLINE" else None
            staff_by = staff_id if channel == "POS" else None
            note = f"Seed 30 ngay Sprint 3 ({channel})"

            await ord_conn.execute(
                """
                INSERT INTO orders (
                    id, order_code, customer_id, channel, status, payment_status,
                    subtotal, discount_amount, shipping_fee, total_amount,
                    shipping_address_snapshot, note, idempotency_key, reservation_id,
                    created_by_staff_id, created_at, updated_at
                )
                VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,NULL,$14,$15,$16)
                ON CONFLICT DO NOTHING
                """,
                order_id,
                order_code,
                cust_id,
                channel,
                status,
                pay_status,
                subtotal,
                discount,
                shipping_fee,
                total_amount,
                ship_snap,
                note,
                idem_ord,
                staff_by,
                created_at,
                updated_at,
            )

            for it in items_data:
                await ord_conn.execute(
                    """
                    INSERT INTO order_items (
                        id, order_id, product_id, product_sku_snapshot, product_name_snapshot,
                        unit_snapshot, quantity, unit_price_snapshot, line_total
                    )
                    VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9)
                    ON CONFLICT DO NOTHING
                    """,
                    it["id"],
                    order_id,
                    it["product_id"],
                    it["sku"],
                    it["name"],
                    it["unit"],
                    it["qty"],
                    it["unit_price"],
                    it["line_total"],
                )

            await ord_conn.execute(
                """
                INSERT INTO order_status_history (id, order_id, old_status, new_status, note, changed_by_user_id, changed_at)
                VALUES ($1,$2,NULL,'PENDING_PAYMENT','Tạo đơn hàng (seed 30 ngày)',$3,$4)
                ON CONFLICT DO NOTHING
                """,
                det_id(f"order_hist.{order_code}.1"),
                order_id,
                staff_by,
                created_at,
            )
            if status != "PENDING_PAYMENT":
                await ord_conn.execute(
                    """
                    INSERT INTO order_status_history (id, order_id, old_status, new_status, note, changed_by_user_id, changed_at)
                    VALUES ($1,$2,'PENDING_PAYMENT',$3,$4,$5,$6)
                    ON CONFLICT DO NOTHING
                    """,
                    det_id(f"order_hist.{order_code}.2"),
                    order_id,
                    status,
                    f"Cập nhật trạng thái {status} (seed 30 ngày)",
                    staff_by or manager_id,
                    updated_at,
                )

            # Payment & Refund tuong ung
            if pay_status in ("PAID", "REFUNDED") and total_amount > 0:
                method = rng.choice(["CASH", "CASH", "BANK_QR"]) if channel == "POS" else rng.choice(["BANK_QR", "VNPAY_MOCK", "MOMO_MOCK"])
                p_status = "REFUNDED" if pay_status == "REFUNDED" else "SUCCEEDED"
                pay_id = det_id(f"payment.{order_code}")
                paid_at = created_at + timedelta(minutes=2)
                await pay_conn.execute(
                    """
                    INSERT INTO payments (
                        id, order_id, order_code, amount, method, status,
                        idempotency_key, provider_transaction_id, paid_at, created_at, updated_at
                    )
                    VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11)
                    ON CONFLICT DO NOTHING
                    """,
                    pay_id,
                    order_id,
                    order_code,
                    total_amount,
                    method,
                    p_status,
                    f"seed-s3-pay-{order_code}",
                    f"TXN-S3-{order_code}",
                    paid_at,
                    created_at,
                    updated_at,
                )
                evt_payload = json.dumps(
                    {"source": "seed_all_6_dbs", "order_code": order_code, "method": method, "status": p_status},
                    ensure_ascii=False,
                )
                await pay_conn.execute(
                    f"""
                    INSERT INTO payment_events (id, payment_id, event_type, provider_event_id, raw_payload, created_at)
                    VALUES ($1,$2,$3,$4,$5::{json_cast},$6)
                    ON CONFLICT DO NOTHING
                    """,
                    det_id(f"pay_event.{order_code}.1"),
                    pay_id,
                    "PAYMENT_SUCCEEDED",
                    f"EVT-S3-{order_code}",
                    evt_payload,
                    paid_at,
                )
                if pay_status == "REFUNDED":
                    ref_at = updated_at + timedelta(minutes=10)
                    await pay_conn.execute(
                        """
                        INSERT INTO refunds (id, payment_id, amount, status, idempotency_key, reason, requested_by_user_id, refunded_at, created_at)
                        VALUES ($1,$2,$3,'SUCCEEDED',$4,'Hoàn tiền mẫu do trái cây dập nhẹ khi giao',$5,$6,$6)
                        ON CONFLICT DO NOTHING
                        """,
                        det_id(f"refund.{order_code}"),
                        pay_id,
                        total_amount,
                        f"seed-s3-ref-{order_code}",
                        manager_id,
                        ref_at,
                    )

    # Doc lai toan bo don va payment S3 tu DB de tinh Read-Model bao dam nhat quan
    ord_rows = await ord_conn.fetch(
        """
        SELECT id, order_code, channel, status, payment_status, subtotal, discount_amount, total_amount, created_at
        FROM orders
        WHERE order_code LIKE 'ORD-S3-%'
        ORDER BY created_at
        """
    )
    orders_list = [dict(r) for r in ord_rows]
    order_ids = [o["id"] for o in orders_list]
    items_by_order: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    if order_ids:
        item_rows = await ord_conn.fetch(
            """
            SELECT order_id, product_id, product_sku_snapshot, product_name_snapshot, unit_snapshot, quantity, line_total
            FROM order_items
            WHERE order_id = ANY($1::uuid[])
            """,
            order_ids,
        )
        for ir in item_rows:
            items_by_order[str(ir["order_id"])].append(dict(ir))
    for o in orders_list:
        o["items"] = items_by_order.get(str(o["id"]), [])

    pay_rows = await pay_conn.fetch(
        """
        SELECT order_id, status, amount
        FROM payments
        WHERE order_code LIKE 'ORD-S3-%'
        """
    )
    payments_by_order: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for pr in pay_rows:
        payments_by_order[str(pr["order_id"])].append(dict(pr))

    return orders_list, payments_by_order


async def sync_reporting_read_model(
    rep_conn: asyncpg.Connection,
    products: List[Dict[str, Any]],
    lots_by_pid: Dict[str, List[Dict[str, Any]]],
    wastage_records: List[Dict[str, Any]],
    orders: List[Dict[str, Any]],
    payments_by_order: Dict[str, List[Dict[str, Any]]],
    today_vn: date,
) -> Dict[str, Any]:
    now_utc = datetime.now(timezone.utc)
    prod_map = {str(p["id"]): p for p in products}
    paid_statuses = {"PAID", "PROCESSING", "SHIPPING", "COMPLETED"}
    cancelled_statuses = {"CANCELLED", "EXPIRED"}

    # 1. inventory_snapshots + avg_cost_by_product (giong sync_service.py)
    avg_cost: Dict[str, Decimal] = {}
    inv_rows = []
    for pid_str, lot_list in lots_by_pid.items():
        prod = prod_map.get(pid_str, {})
        pname = prod.get("name") or f"Sản phẩm {pid_str[:8]}"
        tot_rem = Decimal("0")
        tot_res = Decimal("0")
        exp_qty = Decimal("0")
        inv_val = Decimal("0")
        costs: List[Decimal] = []
        for lot in lot_list:
            rem = Decimal(str(lot["quantity_remaining"]))
            res = Decimal(str(lot["quantity_reserved"]))
            uc = Decimal(str(lot["unit_cost"]))
            costs.append(uc)
            days_until = (lot["expiry_date"] - today_vn).days
            is_expired = days_until < 0 or lot["status"] == "EXPIRED"
            if (not is_expired and 0 <= days_until <= 3) or lot["status"] == "NEAR_EXPIRY":
                exp_qty += rem
            tot_rem += rem
            tot_res += res
            inv_val += rem * uc
        if costs:
            avg_cost[pid_str] = sum(costs) / Decimal(len(costs))
        inv_rows.append((today_vn, uuid.UUID(pid_str), pname, q3(tot_rem), q3(tot_res), q3(exp_qty), q2(inv_val)))

    for row in inv_rows:
        await rep_conn.execute(
            """
            INSERT INTO inventory_snapshots (snapshot_date, product_id, product_name, total_remaining, total_reserved, expiring_soon_qty, inventory_value)
            VALUES ($1,$2,$3,$4,$5,$6,$7)
            ON CONFLICT (snapshot_date, product_id) DO UPDATE SET
                product_name = EXCLUDED.product_name,
                total_remaining = EXCLUDED.total_remaining,
                total_reserved = EXCLUDED.total_reserved,
                expiring_soon_qty = EXCLUDED.expiring_soon_qty,
                inventory_value = EXCLUDED.inventory_value
            """,
            *row,
        )

    # 2. wastage_summary
    w_agg: Dict[Tuple[date, str], Dict[str, Any]] = {}
    for mv in wastage_records:
        r_date = mv["created_at"].astimezone(VN_TZ).date()
        pid_str = mv["product_id"]
        prod = prod_map.get(pid_str, {})
        qty = abs(Decimal(str(mv["quantity_change"])))
        loss = qty * Decimal(str(mv["unit_cost_snapshot"]))
        bucket = w_agg.setdefault(
            (r_date, pid_str),
            {
                "report_date": r_date,
                "product_id": uuid.UUID(pid_str),
                "product_name": prod.get("name") or f"Sản phẩm {pid_str[:8]}",
                "unit": prod.get("unit") or "kg",
                "expired": Decimal("0"),
                "damaged": Decimal("0"),
                "loss": Decimal("0"),
            },
        )
        if mv["movement_type"] == "WASTE_EXPIRED":
            bucket["expired"] += qty
        else:
            bucket["damaged"] += qty
        bucket["loss"] += loss

    for b in w_agg.values():
        await rep_conn.execute(
            """
            INSERT INTO wastage_summary (report_date, product_id, product_name, unit, expired_quantity, damaged_quantity, total_loss_cost, updated_at)
            VALUES ($1,$2,$3,$4,$5,$6,$7,$8)
            ON CONFLICT (report_date, product_id) DO UPDATE SET
                product_name = EXCLUDED.product_name,
                unit = EXCLUDED.unit,
                expired_quantity = EXCLUDED.expired_quantity,
                damaged_quantity = EXCLUDED.damaged_quantity,
                total_loss_cost = EXCLUDED.total_loss_cost,
                updated_at = EXCLUDED.updated_at
            """,
            b["report_date"],
            b["product_id"],
            b["product_name"],
            b["unit"],
            q3(b["expired"]),
            q3(b["damaged"]),
            q2(b["loss"]),
            now_utc,
        )

    # 3. daily_sales_summary & product_sales_summary
    d_agg: Dict[date, Dict[str, Any]] = {}
    p_agg: Dict[Tuple[date, str], Dict[str, Any]] = {}
    for o in orders:
        r_date = o["created_at"].astimezone(VN_TZ).date()
        daily = d_agg.setdefault(
            r_date,
            {
                "total": 0,
                "pos": 0,
                "online": 0,
                "cancelled": 0,
                "gross": Decimal("0"),
                "discount": Decimal("0"),
                "net": Decimal("0"),
            },
        )
        daily["total"] += 1
        ch = str(o["channel"]).upper()
        if ch == "POS":
            daily["pos"] += 1
        elif ch == "ONLINE":
            daily["online"] += 1
        st = str(o["status"]).upper()
        ps = str(o["payment_status"]).upper()
        if st in cancelled_statuses:
            daily["cancelled"] += 1
        if not (st in paid_statuses or ps in ("PAID", "REFUNDED")):
            continue
        subtotal = Decimal(str(o["subtotal"]))
        discount = Decimal(str(o["discount_amount"]))
        total_amount = Decimal(str(o["total_amount"]))
        ord_pays = payments_by_order.get(str(o["id"]), [])
        refunded = total_amount if (ps == "REFUNDED" or any(p["status"] == "REFUNDED" for p in ord_pays)) else Decimal("0")
        daily["gross"] += subtotal
        daily["discount"] += discount
        daily["net"] += max(Decimal("0"), total_amount - refunded)
        if refunded >= total_amount:
            continue
        for it in o["items"]:
            pid_str = str(it["product_id"])
            qty = Decimal(str(it["quantity"]))
            lt = Decimal(str(it["line_total"]))
            cogs = qty * avg_cost.get(pid_str, Decimal("0"))
            pb = p_agg.setdefault(
                (r_date, pid_str),
                {
                    "report_date": r_date,
                    "product_id": uuid.UUID(pid_str),
                    "sku": it["product_sku_snapshot"],
                    "name": it["product_name_snapshot"],
                    "unit": it["unit_snapshot"],
                    "qty": Decimal("0"),
                    "rev": Decimal("0"),
                    "cogs": Decimal("0"),
                },
            )
            pb["qty"] += qty
            pb["rev"] += lt
            pb["cogs"] += cogs

    for r_date, da in d_agg.items():
        await rep_conn.execute(
            """
            INSERT INTO daily_sales_summary (
                report_date, total_orders, pos_orders, online_orders, cancelled_orders,
                gross_revenue, discount_total, net_revenue, updated_at
            )
            VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9)
            ON CONFLICT (report_date) DO UPDATE SET
                total_orders = EXCLUDED.total_orders,
                pos_orders = EXCLUDED.pos_orders,
                online_orders = EXCLUDED.online_orders,
                cancelled_orders = EXCLUDED.cancelled_orders,
                gross_revenue = EXCLUDED.gross_revenue,
                discount_total = EXCLUDED.discount_total,
                net_revenue = EXCLUDED.net_revenue,
                updated_at = EXCLUDED.updated_at
            """,
            r_date,
            da["total"],
            da["pos"],
            da["online"],
            da["cancelled"],
            q2(da["gross"]),
            q2(da["discount"]),
            q2(da["net"]),
            now_utc,
        )

    for pb in p_agg.values():
        await rep_conn.execute(
            """
            INSERT INTO product_sales_summary (
                report_date, product_id, product_sku, product_name, unit,
                quantity_sold, revenue, estimated_cogs, updated_at
            )
            VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9)
            ON CONFLICT (report_date, product_id) DO UPDATE SET
                product_sku = EXCLUDED.product_sku,
                product_name = EXCLUDED.product_name,
                unit = EXCLUDED.unit,
                quantity_sold = EXCLUDED.quantity_sold,
                revenue = EXCLUDED.revenue,
                estimated_cogs = EXCLUDED.estimated_cogs,
                updated_at = EXCLUDED.updated_at
            """,
            pb["report_date"],
            pb["product_id"],
            pb["sku"],
            pb["name"],
            pb["unit"],
            q3(pb["qty"]),
            q2(pb["rev"]),
            q2(pb["cogs"]),
            now_utc,
        )

    # 4. sync_checkpoints
    for src in ("catalog-service", "inventory-service", "order-service", "payment-service"):
        await rep_conn.execute(
            """
            INSERT INTO sync_checkpoints (source_service, last_synced_at, status, last_error)
            VALUES ($1,$2,'SUCCESS',NULL)
            ON CONFLICT (source_service) DO UPDATE SET
                last_synced_at = EXCLUDED.last_synced_at,
                status = EXCLUDED.status,
                last_error = EXCLUDED.last_error
            """,
            src,
            now_utc,
        )

    total_net = sum((v["net"] for v in d_agg.values()), Decimal("0"))
    total_loss = sum((v["loss"] for v in w_agg.values()), Decimal("0"))
    return {
        "days_seeded": len(d_agg),
        "total_orders_s3": len(orders),
        "net_revenue_30d": str(q2(total_net)),
        "wastage_loss_30d": str(q2(total_loss)),
        "snapshot_products": len(inv_rows),
    }


async def collect_counts(conns: Dict[str, asyncpg.Connection]) -> Dict[str, int]:
    checks = [
        ("auth", "roles"),
        ("auth", "users"),
        ("auth", "user_roles"),
        ("catalog", "categories"),
        ("catalog", "products"),
        ("inventory", "suppliers"),
        ("inventory", "purchase_orders"),
        ("inventory", "purchase_items"),
        ("inventory", "stock_lots"),
        ("inventory", "stock_movements"),
        ("order", "customers"),
        ("order", "orders"),
        ("order", "order_items"),
        ("order", "order_status_history"),
        ("payment", "payments"),
        ("payment", "payment_events"),
        ("payment", "refunds"),
        ("reporting", "daily_sales_summary"),
        ("reporting", "product_sales_summary"),
        ("reporting", "wastage_summary"),
        ("reporting", "inventory_snapshots"),
        ("reporting", "sync_checkpoints"),
    ]
    out: Dict[str, int] = {}
    for svc, tbl in checks:
        out[f"{svc}.{tbl}"] = int(await conns[svc].fetchval(f'SELECT COUNT(*) FROM "{tbl}"'))
    return out


async def main(as_of_str: str | None) -> None:
    today_vn = date.fromisoformat(as_of_str) if as_of_str else datetime.now(VN_TZ).date()
    conns: Dict[str, asyncpg.Connection] = {}
    try:
        for short, full in [
            ("auth", "auth-service"),
            ("catalog", "catalog-service"),
            ("inventory", "inventory-service"),
            ("order", "order-service"),
            ("payment", "payment-service"),
            ("reporting", "reporting-service"),
        ]:
            conns[short] = await asyncpg.connect(load_pg_url(full), timeout=5)

        _, staff_map = await ensure_customer_account(conns["auth"])
        products = await fetch_catalog_products(conns["catalog"])
        wh_id = staff_map.get("warehouse@fruitstore.com") or staff_map.get("admin@fruitstore.com") or next(iter(staff_map.values()))

        lots_by_pid, wastage_records = await seed_inventory(conns["inventory"], products, today_vn, wh_id)
        orders, pays_by_order = await seed_orders_and_payments(conns["order"], conns["payment"], products, staff_map, today_vn)
        summary = await sync_reporting_read_model(
            conns["reporting"], products, lots_by_pid, wastage_records, orders, pays_by_order, today_vn
        )
        counts = await collect_counts(conns)
        print(json.dumps({"as_of_date": str(today_vn), "summary": summary, "counts": counts}, ensure_ascii=False, indent=2))
    finally:
        for c in conns.values():
            await c.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Seed tong hop 6 DB FruitStore (30 ngay)")
    parser.add_argument("--as-of-date", default=None, help="Ngay moc YYYY-MM-DD (mac dinh: hom nay Asia/Ho_Chi_Minh)")
    args = parser.parse_args()
    asyncio.run(main(args.as_of_date))