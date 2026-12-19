"""
Bo kiem thu song (Live QA) Sprint 3 qua API Gateway (:8000):
- 5.3: 5 nhom Reporting API, RBAC 5 vai tro, che du lieu WAREHOUSE, Decimal NFR-K04,
       Sync thu cong + Idempotency, expire-overdue (Scheduler S9).
- 5.4: Gateway security (401/403/strip headers/X-Request-ID), Audit Log immutability,
       DB-per-Service isolation (NFR-S08), Rate limit 429 (NFR-S04).
- 5.5: Benchmark do tre NFR-P01..P06 (sequential + concurrent dashboard).
- AC-11: Co lap loi khi reporting-service (:8006) dung -> 502 rieng /reports, POS & /shop van hoat dong.
Khong in mat khau, token hay INTERNAL_API_KEY.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import pathlib
import re
import statistics
import time
import uuid
from typing import Any, Dict, List, Optional, Tuple

import asyncpg
import httpx

ROOT = pathlib.Path(__file__).resolve().parent.parent
GW = "http://127.0.0.1:8000"
TOKEN_CACHE = pathlib.Path(os.environ.get("TEMP", ".")) / "fruitstore_qa" / "tokens.json"

ACCOUNTS = {
    "ADMIN": ("admin@fruitstore.com", os.environ.get("SEED_ADMIN_PASSWORD", "Admin@123")),
    "MANAGER": ("manager@fruitstore.com", os.environ.get("SEED_MANAGER_PASSWORD", "Manager@123")),
    "STAFF": ("staff@fruitstore.com", os.environ.get("SEED_STAFF_PASSWORD", "Staff@123")),
    "WAREHOUSE": ("warehouse@fruitstore.com", os.environ.get("SEED_WAREHOUSE_PASSWORD", "Warehouse@123")),
    "CUSTOMER": ("customer@fruitstore.com", os.environ.get("SEED_CUSTOMER_PASSWORD", "Customer@123")),
}

MONEY_RE = re.compile(r"^-?\d+\.\d{2}$")
QTY_RE = re.compile(r"^-?\d+\.\d{3}$")


def read_env_var(rel_path: str, key: str) -> str:
    p = ROOT / rel_path
    if not p.exists():
        return ""
    for line in p.read_text(encoding="utf-8", errors="ignore").splitlines():
        s = line.strip()
        if s.startswith(f"{key}="):
            return s.split("=", 1)[1].strip().strip('"').strip("'")
    return ""


def parse_pg_url(url: str) -> Tuple[str, str]:
    pg_url = re.sub(r"^postgresql\+[a-z0-9_]+://", "postgresql://", url)
    m = re.search(r"://([^:]+):([^@]+)@([^/]+)/(.+)$", pg_url)
    if not m:
        return "", ""
    return m.group(1), pg_url


def auth_hdr(tokens: Dict[str, str], role: str, req_id: Optional[str] = None) -> Dict[str, str]:
    h = {"Authorization": f"Bearer {tokens[role]}"}
    if req_id:
        h["X-Request-ID"] = req_id
    return h


def status_tag(ok: bool) -> str:
    return "PASS" if ok else "FAIL"


def save_tokens(tokens: Dict[str, str]) -> None:
    TOKEN_CACHE.parent.mkdir(parents=True, exist_ok=True)
    TOKEN_CACHE.write_text(json.dumps(tokens), encoding="utf-8")


def load_tokens() -> Dict[str, str]:
    if not TOKEN_CACHE.exists():
        return {}
    return json.loads(TOKEN_CACHE.read_text(encoding="utf-8"))


async def run_phase_main() -> None:
    internal_key = read_env_var("backend/gateway/.env", "INTERNAL_API_KEY")
    tokens: Dict[str, str] = {}
    results: List[str] = []

    async with httpx.AsyncClient(timeout=30.0) as client:
        # 0. Login 5 vai tro
        results.append("=== 0. LOGIN 5 VAI TRO QUA GATEWAY ===")
        for role, (email, pw) in ACCOUNTS.items():
            r = await client.post(f"{GW}/api/v1/auth/login", json={"email": email, "password": pw})
            body = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
            tok = body.get("access_token") or (body.get("tokens") or {}).get("access_token")
            if r.status_code == 200 and tok:
                tokens[role] = tok
                results.append(f"  [PASS] Login {role} ({email}) -> 200")
            else:
                results.append(f"  [FAIL] Login {role} ({email}) -> {r.status_code} {str(body)[:120]}")
        save_tokens(tokens)

        if "ADMIN" not in tokens:
            print("\n".join(results))
            return

        # 1. MUC 5.3 - Reporting API, RBAC, Decimal, Validation, Sync, Scheduler
        results.append("=== 1. MUC 5.3: REPORTING API & RBAC ===")
        r_health = await client.get(f"{GW}/api/v1/reports/health")
        results.append(f"  [{status_tag(r_health.status_code == 200)}] GET /reports/health (public) -> {r_health.status_code}")

        # Ma tran RBAC 5 vai tro x 7 endpoints
        endpoints = [
            ("GET", "/api/v1/reports/revenue?period=day", {"ADMIN": 200, "MANAGER": 200, "WAREHOUSE": 403, "STAFF": 403, "CUSTOMER": 403}),
            ("GET", "/api/v1/reports/top-products?sort_by=revenue&limit=10", {"ADMIN": 200, "MANAGER": 200, "WAREHOUSE": 403, "STAFF": 403, "CUSTOMER": 403}),
            ("GET", "/api/v1/reports/inventory-summary?expiring_days=3", {"ADMIN": 200, "MANAGER": 200, "WAREHOUSE": 200, "STAFF": 403, "CUSTOMER": 403}),
            ("GET", "/api/v1/reports/wastage", {"ADMIN": 200, "MANAGER": 200, "WAREHOUSE": 200, "STAFF": 403, "CUSTOMER": 403}),
            ("GET", "/api/v1/reports/dashboard", {"ADMIN": 200, "MANAGER": 200, "WAREHOUSE": 200, "STAFF": 403, "CUSTOMER": 403}),
            ("GET", "/api/v1/reports/sync/status", {"ADMIN": 200, "MANAGER": 200, "WAREHOUSE": 200, "STAFF": 403, "CUSTOMER": 403}),
        ]
        rbac_ok = True
        rbac_fails = []
        for method, path, expect_map in endpoints:
            for role, exp in expect_map.items():
                if role not in tokens:
                    continue
                r = await client.request(method, f"{GW}{path}", headers=auth_hdr(tokens, role))
                if r.status_code != exp:
                    rbac_ok = False
                    rbac_fails.append(f"{role} {path}: got {r.status_code} exp {exp}")
        results.append(f"  [{status_tag(rbac_ok)}] RBAC matrix 30 checks (5 roles x 6 GET endpoints)" + ("" if rbac_ok else f" | {'; '.join(rbac_fails)}"))

        # Kiem tra chi tiet payload & NFR-K04 (Decimal string)
        rev_pre = (await client.get(f"{GW}/api/v1/reports/revenue?period=day", headers=auth_hdr(tokens, "ADMIN"))).json()
        rev_wk = await client.get(f"{GW}/api/v1/reports/revenue?period=week", headers=auth_hdr(tokens, "MANAGER"))
        rev_mo = await client.get(f"{GW}/api/v1/reports/revenue?period=month", headers=auth_hdr(tokens, "MANAGER"))
        rev_bad = await client.get(f"{GW}/api/v1/reports/revenue?from_date=2026-12-20&to_date=2026-12-01", headers=auth_hdr(tokens, "ADMIN"))
        top_q = (await client.get(f"{GW}/api/v1/reports/top-products?sort_by=quantity&limit=5", headers=auth_hdr(tokens, "ADMIN"))).json()
        inv_s = (await client.get(f"{GW}/api/v1/reports/inventory-summary?expiring_days=3", headers=auth_hdr(tokens, "ADMIN"))).json()
        wst = (await client.get(f"{GW}/api/v1/reports/wastage", headers=auth_hdr(tokens, "ADMIN"))).json()
        dash_adm = (await client.get(f"{GW}/api/v1/reports/dashboard", headers=auth_hdr(tokens, "ADMIN"))).json()
        dash_wh = (await client.get(f"{GW}/api/v1/reports/dashboard", headers=auth_hdr(tokens, "WAREHOUSE"))).json()

        sum_pre = rev_pre.get("summary", {})
        kpis_adm = dash_adm.get("kpis", {})
        kpis_wh = dash_wh.get("kpis", {})

        dec_ok = (
            isinstance(sum_pre.get("net_revenue"), str) and bool(MONEY_RE.match(sum_pre.get("net_revenue", "")))
            and isinstance(inv_s.get("total_remaining"), str) and bool(QTY_RE.match(inv_s.get("total_remaining", "")))
            and isinstance(wst.get("summary", {}).get("total_loss_cost"), str) and bool(MONEY_RE.match(wst["summary"]["total_loss_cost"]))
        )
        wh_masked = (
            kpis_wh.get("today_revenue") is None
            and kpis_wh.get("avg_order_value") is None
            and dash_wh.get("revenue_7d") == []
            and dash_wh.get("top_products_7d") == []
            and kpis_wh.get("expiring_soon_count") is not None
        )
        results.append(f"  [{status_tag(dec_ok)}] Decimal strings NFR-K04: net={sum_pre.get('net_revenue')} rem={inv_s.get('total_remaining')} loss={wst.get('summary',{}).get('total_loss_cost')}")
        results.append(f"  [{status_tag(rev_wk.status_code == 200 and rev_mo.status_code == 200)}] period=week ({rev_wk.status_code}, {len(rev_wk.json().get('series',[]))} buckets) | month ({rev_mo.status_code}, {len(rev_mo.json().get('series',[]))} buckets)")
        results.append(f"  [{status_tag(rev_bad.status_code in (400, 422))}] Invalid date range (from>to) -> {rev_bad.status_code}")
        results.append(f"  [{status_tag(wh_masked)}] WAREHOUSE dashboard masking (rev=None, list=[], wh_kpis visible)")
        results.append(f"  [INFO] PRE-SYNC KPI: orders_30d={sum_pre.get('total_orders')} pos={sum_pre.get('pos_orders')} online={sum_pre.get('online_orders')} rev_net={sum_pre.get('net_revenue')} top1={(top_q.get('items') or [{}])[0].get('product_sku')} today_rev={kpis_adm.get('today_revenue')} low_stock={kpis_adm.get('low_stock_count')} expiring={kpis_adm.get('expiring_soon_count')}")

        # Kiem tra RBAC POST /reports/sync (403 cho WAREHOUSE/STAFF/CUSTOMER)
        sync_rbac_ok = True
        for r_role in ("WAREHOUSE", "STAFF", "CUSTOMER"):
            if r_role in tokens:
                rs = await client.post(f"{GW}/api/v1/reports/sync", headers=auth_hdr(tokens, r_role))
                if rs.status_code != 403:
                    sync_rbac_ok = False
        results.append(f"  [{status_tag(sync_rbac_ok)}] POST /reports/sync blocks WAREHOUSE/STAFF/CUSTOMER (403)")

        # Benchmark NFR-P05 TRUOC sync (de do Read-Model sach)
        results.append("=== 2. MUC 5.5: BENCHMARK HIEU NANG (QUA GATEWAY :8000) ===")
        bench_targets = [
            ("GET /auth/me", "/api/v1/auth/me", "ADMIN"),
            ("GET /catalog/products", "/api/v1/catalog/products", None),
            ("GET /inventory/stock/public", "/api/v1/inventory/stock/public", None),
            ("GET /inventory/lots", "/api/v1/inventory/lots", "WAREHOUSE"),
            ("GET /orders", "/api/v1/orders", "STAFF"),
            ("GET /payments", "/api/v1/payments", "STAFF"),
            ("GET /reports/dashboard (NFR-P05<=2s)", "/api/v1/reports/dashboard", "ADMIN"),
            ("GET /reports/revenue?period=day", "/api/v1/reports/revenue?period=day", "ADMIN"),
            ("GET /reports/top-products", "/api/v1/reports/top-products", "ADMIN"),
            ("GET /reports/inventory-summary", "/api/v1/reports/inventory-summary", "ADMIN"),
            ("GET /reports/wastage", "/api/v1/reports/wastage", "ADMIN"),
        ]
        for label, path, role in bench_targets:
            hdrs = auth_hdr(tokens, role) if role else {}
            times_ms: List[float] = []
            codes = set()
            for _ in range(10):
                t0 = time.perf_counter()
                r = await client.get(f"{GW}{path}", headers=hdrs)
                times_ms.append((time.perf_counter() - t0) * 1000)
                codes.add(r.status_code)
            times_ms.sort()
            avg_ms = statistics.mean(times_ms)
            p95_ms = times_ms[min(len(times_ms) - 1, int(len(times_ms) * 0.95))]
            max_ms = times_ms[-1]
            ok_p = codes == {200} and (max_ms <= 2000.0 if "dashboard" in label else True)
            results.append(f"  [{status_tag(ok_p)}] {label}: codes={sorted(codes)} avg={avg_ms:.1f}ms p95={p95_ms:.1f}ms max={max_ms:.1f}ms")

        # 10 concurrent GET /reports/dashboard
        async def hit_dash() -> Tuple[int, float]:
            t0 = time.perf_counter()
            r = await client.get(f"{GW}/api/v1/reports/dashboard", headers=auth_hdr(tokens, "ADMIN"))
            return r.status_code, (time.perf_counter() - t0) * 1000

        t_wall0 = time.perf_counter()
        burst = await asyncio.gather(*(hit_dash() for _ in range(10)))
        wall_ms = (time.perf_counter() - t_wall0) * 1000
        b_codes = sorted({c for c, _ in burst})
        b_max = max(ms for _, ms in burst)
        results.append(f"  [{status_tag(b_codes == [200] and b_max <= 2000.0)}] 10x concurrent /reports/dashboard: codes={b_codes} max={b_max:.1f}ms wall={wall_ms:.1f}ms")

        # Chay POST /reports/sync 2 lan de kiem tra live sync & idempotency
        results.append("=== 3. LIVE SYNC READ-MODEL (2 LAN) & SCHEDULER S9 ===")
        sync_client = httpx.AsyncClient(timeout=90.0)
        try:
            t_s1 = time.perf_counter()
            s1 = await sync_client.post(f"{GW}/api/v1/reports/sync", headers=auth_hdr(tokens, "ADMIN"))
            s1_ms = (time.perf_counter() - t_s1) * 1000
            s1_body = s1.json() if s1.headers.get("content-type", "").startswith("application/json") else {}
            results.append(f"  [{status_tag(s1.status_code == 200)}] Sync #1 -> {s1.status_code} ({s1_ms:.0f}ms) status={s1_body.get('status')} days={s1_body.get('days_processed')}")
            for cp in s1_body.get("checkpoints", []):
                results.append(f"    checkpoint {cp.get('source_service')}: {cp.get('status')} err={cp.get('last_error')}")

            rev_post1 = (await client.get(f"{GW}/api/v1/reports/revenue?period=day", headers=auth_hdr(tokens, "ADMIN"))).json().get("summary", {})
            t_s2 = time.perf_counter()
            s2 = await sync_client.post(f"{GW}/api/v1/reports/sync", headers=auth_hdr(tokens, "ADMIN"))
            s2_ms = (time.perf_counter() - t_s2) * 1000
            rev_post2 = (await client.get(f"{GW}/api/v1/reports/revenue?period=day", headers=auth_hdr(tokens, "ADMIN"))).json().get("summary", {})
            idem_ok = (s2.status_code == 200 and rev_post1 == rev_post2)
            results.append(f"  [{status_tag(idem_ok)}] Sync #2 idempotency -> {s2.status_code} ({s2_ms:.0f}ms) post1_eq_post2={rev_post1 == rev_post2}")
            results.append(f"  [INFO] POST-SYNC vs PRE-SYNC: orders {sum_pre.get('total_orders')}->{rev_post1.get('total_orders')} | net_rev {sum_pre.get('net_revenue')}->{rev_post1.get('net_revenue')}")
        finally:
            await sync_client.aclose()

        # Goi expire-overdue noi bo (:8003 va :8004)
        int_hdr = {"X-Internal-Key": internal_key, "X-User-Role": "ADMIN", "X-User-Id": str(uuid.uuid4())}
        r_exp_inv = await client.post("http://127.0.0.1:8003/api/v1/inventory/reservations/expire-overdue", headers=int_hdr)
        r_exp_ord = await client.post("http://127.0.0.1:8004/api/v1/orders/expire-overdue", headers=int_hdr)
        results.append(f"  [{status_tag(r_exp_inv.status_code == 200)}] Scheduler target inventory expire-overdue -> {r_exp_inv.status_code} {r_exp_inv.text[:100]}")
        results.append(f"  [{status_tag(r_exp_ord.status_code == 200)}] Scheduler target order expire-overdue -> {r_exp_ord.status_code} {r_exp_ord.text[:100]}")

        # 4. MUC 5.4 - Gateway security, Header spoofing, Request-ID, Audit Logs
        results.append("=== 4. MUC 5.4: GATEWAY SECURITY & AUDIT LOGS ===")
        no_jwt = await client.get(f"{GW}/api/v1/reports/dashboard")
        spoof = await client.get(
            f"{GW}/api/v1/reports/dashboard",
            headers={"X-User-Role": "ADMIN", "X-User-Id": str(uuid.uuid4()), "X-Internal-Key": internal_key},
        )
        blk_rep = await client.post(
            f"{GW}/api/v1/reports/internal/sync",
            headers={**auth_hdr(tokens, "ADMIN"), "X-Internal-Key": internal_key},
        )
        blk_auth = await client.get(f"{GW}/api/v1/auth/internal/users/{uuid.uuid4()}", headers=auth_hdr(tokens, "ADMIN"))
        blk_ord = await client.get(f"{GW}/api/v1/orders/internal/{uuid.uuid4()}", headers=auth_hdr(tokens, "ADMIN"))
        direct_no_key = await client.get("http://127.0.0.1:8006/api/v1/reports/dashboard", headers={"X-User-Role": "ADMIN"})
        trace_id = f"qa-trace-{uuid.uuid4().hex[:8]}"
        r_trace = await client.get(f"{GW}/api/v1/reports/health", headers={"X-Request-ID": trace_id})
        echo_ok = r_trace.headers.get("x-request-id") == trace_id

        results.append(f"  [{status_tag(no_jwt.status_code == 401)}] No JWT /reports/dashboard -> {no_jwt.status_code}")
        results.append(f"  [{status_tag(spoof.status_code == 401)}] Spoofed X-User-Role + X-Internal-Key -> {spoof.status_code}")
        results.append(f"  [{status_tag(blk_rep.status_code == 403 and blk_auth.status_code == 403 and blk_ord.status_code == 403)}] Gateway blocks /internal/* -> rep={blk_rep.status_code} auth={blk_auth.status_code} ord={blk_ord.status_code}")
        results.append(f"  [{status_tag(direct_no_key.status_code == 403)}] Direct :8006 without X-Internal-Key -> {direct_no_key.status_code}")
        results.append(f"  [{status_tag(echo_ok)}] X-Request-ID trace echo -> {r_trace.headers.get('x-request-id')}")

        # Audit Logs RBAC & immutability
        aud_map = {}
        for role in ("ADMIN", "MANAGER", "STAFF", "WAREHOUSE", "CUSTOMER"):
            if role in tokens:
                ra = await client.get(f"{GW}/api/v1/auth/audit-logs", headers=auth_hdr(tokens, role))
                aud_map[role] = ra.status_code
                if role == "ADMIN" and ra.status_code == 200:
                    ab = ra.json()
                    aud_total = ab.get("total", len(ab.get("items", [])))
        aud_del = await client.delete(f"{GW}/api/v1/auth/audit-logs", headers=auth_hdr(tokens, "ADMIN"))
        aud_patch = await client.patch(f"{GW}/api/v1/auth/audit-logs", headers=auth_hdr(tokens, "ADMIN"), json={})
        aud_put = await client.put(f"{GW}/api/v1/auth/audit-logs/{uuid.uuid4()}", headers=auth_hdr(tokens, "ADMIN"), json={})
        aud_rbac_ok = aud_map.get("ADMIN") == 200 and aud_map.get("STAFF") == 403 and aud_map.get("CUSTOMER") == 403 and aud_map.get("WAREHOUSE") == 403
        aud_imm_ok = aud_del.status_code in (404, 405) and aud_patch.status_code in (404, 405) and aud_put.status_code in (404, 405)
        results.append(f"  [{status_tag(aud_rbac_ok)}] GET /auth/audit-logs RBAC: {aud_map} (total={locals().get('aud_total', 'N/A')})")
        results.append(f"  [{status_tag(aud_imm_ok)}] Audit log mutation blocked: DEL={aud_del.status_code} PATCH={aud_patch.status_code} PUT={aud_put.status_code}")

    # 5. Kiem tra DB isolation NFR-S08 & trigger auth_audit_logs
    results.append("=== 5. NFR-S08 CO LAP DB & AUDIT LOG TRIGGER ===")
    db_users = {}
    db_urls = {}
    for short, svc in [
        ("auth", "auth-service"),
        ("catalog", "catalog-service"),
        ("inventory", "inventory-service"),
        ("order", "order-service"),
        ("payment", "payment-service"),
        ("reporting", "reporting-service"),
    ]:
        u, pgu = parse_pg_url(read_env_var(f"backend/services/{svc}/.env", "DATABASE_URL"))
        db_users[short] = u
        db_urls[short] = pgu
    results.append(f"  [INFO] Active DB users: {db_users}")

    # Thu ket noi cheo bang 3 role co lap
    cross_tests = [
        ("auth", "fruitstore_catalog_db"),
        ("catalog", "fruitstore_inventory_db"),
        ("reporting", "fruitstore_order_db"),
    ]
    for src, target_db in cross_tests:
        cross_url = re.sub(r"/[^/]+$", f"/{target_db}", db_urls[src])
        try:
            c = await asyncpg.connect(cross_url, timeout=3)
            await c.close()
            results.append(f"  [FAIL] NFR-S08 {db_users[src]} CONNECTED TO {target_db}!")
        except Exception as e:
            results.append(f"  [PASS] NFR-S08 {db_users[src]} blocked from {target_db} ({type(e).__name__})")

    try:
        ac = await asyncpg.connect(db_urls["auth"], timeout=3)
        trigs = await ac.fetch("SELECT tgname FROM pg_trigger WHERE tgrelid = 'auth_audit_logs'::regclass AND NOT tgisinternal")
        await ac.close()
        results.append(f"  [INFO] auth_audit_logs triggers: {[r['tgname'] for r in trigs]}")
    except Exception as e:
        results.append(f"  [INFO] trigger check err: {type(e).__name__}")

    print("\n".join(results))


async def run_phase_ac11() -> None:
    tokens = load_tokens()
    results = ["=== 6. AC-11: CO LAP LOI KHI REPORTING-SERVICE (:8006) TAT ==="]
    async with httpx.AsyncClient(timeout=10.0) as client:
        r_rep = await client.get(f"{GW}/api/v1/reports/dashboard", headers=auth_hdr(tokens, "ADMIN"))
        results.append(f"  [{status_tag(r_rep.status_code == 502)}] GET /reports/dashboard -> {r_rep.status_code} {r_rep.text[:100]}")

        r_cat = await client.get(f"{GW}/api/v1/catalog/products")
        r_stk = await client.get(f"{GW}/api/v1/inventory/stock/public")
        r_ord = await client.get(f"{GW}/api/v1/orders", headers=auth_hdr(tokens, "STAFF"))
        r_pay = await client.get(f"{GW}/api/v1/payments", headers=auth_hdr(tokens, "STAFF"))
        results.append(f"  [{status_tag(r_cat.status_code == 200 and r_stk.status_code == 200)}] /shop APIs alive -> catalog={r_cat.status_code} stock/public={r_stk.status_code}")
        results.append(f"  [{status_tag(r_ord.status_code == 200 and r_pay.status_code == 200)}] POS reads alive -> orders={r_ord.status_code} payments={r_pay.status_code}")

        # Thu tao 1 don POS that + thanh toan CASH trong luc reporting-service dang tat
        prods = r_cat.json().get("items", []) if r_cat.status_code == 200 else []
        target = next((p for p in prods if p.get("sku") == "TAO-FUJI-01"), prods[0] if prods else None)
        if target:
            r_new_ord = await client.post(
                f"{GW}/api/v1/orders",
                headers={**auth_hdr(tokens, "STAFF"), "Idempotency-Key": f"qa-ac11-ord-{uuid.uuid4().hex[:10]}"},
                json={"channel": "POS", "note": "QA AC-11 reporting offline", "items": [{"product_id": target["id"], "quantity": "1.000"}]},
            )
            if r_new_ord.status_code in (200, 201):
                ob = r_new_ord.json()
                results.append(f"  [PASS] POS POST /orders while reporting down -> {r_new_ord.status_code} ({ob.get('order_code')})")
                r_new_pay = await client.post(
                    f"{GW}/api/v1/payments",
                    headers={**auth_hdr(tokens, "STAFF"), "Idempotency-Key": f"qa-ac11-pay-{uuid.uuid4().hex[:10]}"},
                    json={"order_id": ob["id"], "order_code": ob["order_code"], "amount": ob["total_amount"], "method": "CASH"},
                )
                results.append(f"  [{status_tag(r_new_pay.status_code in (200, 201))}] POS POST /payments CASH while reporting down -> {r_new_pay.status_code}")
            else:
                results.append(f"  [FAIL] POS POST /orders while reporting down -> {r_new_ord.status_code} {r_new_ord.text[:160]}")
    print("\n".join(results))


async def run_phase_ratelimit() -> None:
    results = ["=== 7. MUC 5.4: RATE LIMIT LOGIN (NFR-S04) ==="]
    codes = []
    retry_after = None
    body_code = None
    async with httpx.AsyncClient(timeout=10.0) as client:
        for i in range(6):
            r = await client.post(
                f"{GW}/api/v1/auth/login",
                json={"email": "ratelimit-probe@invalid.local", "password": f"WrongPass#{i}"},
            )
            codes.append(r.status_code)
            if r.status_code == 429:
                retry_after = r.headers.get("retry-after")
                body_code = r.json().get("code")
    ok_rl = codes[:5] == [401] * 5 and codes[5] == 429
    results.append(f"  [{status_tag(ok_rl)}] 6 rapid failed logins -> codes={codes} code={body_code} Retry-After={retry_after}")
    print("\n".join(results))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--phase", choices=["main", "ac11-down", "ratelimit"], required=True)
    args = ap.parse_args()
    if args.phase == "main":
        asyncio.run(run_phase_main())
    elif args.phase == "ac11-down":
        asyncio.run(run_phase_ac11())
    else:
        asyncio.run(run_phase_ratelimit())