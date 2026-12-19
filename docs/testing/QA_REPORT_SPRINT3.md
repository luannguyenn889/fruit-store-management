# BÁO CÁO QA & NGHIỆM THU SPRINT 3 — TV5

- **Ngày kiểm thử:** 2026-12-19
- **Nhánh Git:** `test/sprint3-e2e`
- **Vai trò:** TV5 (QA / Release / E2E) — không chỉnh sửa code nghiệp vụ của TV1–TV4
- **Môi trường:** Native Windows, 6 microservice lõi (`:8001`–`:8006`), API Gateway (`:8000`), Frontend Angular (`:4200`), Cypress `16.2.1`

## 1. Tổng hợp kết quả theo hạng mục

| Mục | Hạng mục kiểm thử | Trạng thái | Bằng chứng chính |
|---|---|:---:|---|
| 5.1 | Seed 30 ngày (`FR-H03`, `scripts/seed_all_6_dbs.py`) | PASS | Chạy lặp 2 lần khớp tuyệt đối. Pre-sync: `166` đơn (`106` POS, `60` Online), doanh thu thuần `37.939.750,00` đ. Post-sync: `170` đơn (`108` POS, `62` Online, `17` huỷ), tổng gốc `40.215.250,00` đ, giảm giá `1.530.000,00` đ, doanh thu thuần `38.199.750,00` đ |
| 5.2 | Migration & Backup/Restore 6 DB (`FR-H04`) | PASS | `auth-service` (`0002`), `catalog-service` (`0001`), `reporting-service` (`upgrade head → downgrade base → upgrade head`) đạt; backup/restore 6/6 DB khớp SHA-256 |
| 5.3 | Reporting API, RBAC, Decimal `NFR-K04`, `expire-overdue` | PASS | 30/30 check RBAC đúng ma trận; Decimal chuẩn (`net=37939750.00`, `rem=360.000`, `loss=1060322.50`); `period=week` (5 buckets), `period=month` (2 buckets); `from>to` trả `400`; `WAREHOUSE` bị che doanh thu; `POST /reports/sync` chặn `WAREHOUSE`/`STAFF`/`CUSTOMER` (`403`); `expire-overdue` (`:8003`, `:8004`) trả `200`; direct `:8006/api/v1/reports/internal/sync` trả `200 SUCCESS` (`42.749ms`, 4/4 checkpoint `SUCCESS`, `err=None`) |
| 5.3 | `POST /api/v1/reports/sync` qua Gateway | FAIL | Cả 2 lần trả `502` sau `~15.276–15.277ms` (**BUG-03**) |
| 5.4 | Bảo mật Gateway, Rate Limit `NFR-S04`, Audit Log | PASS* | No JWT `401`; spoof header `X-User-Role` + `X-Internal-Key` `401`; `/internal/*` `403` (`rep`/`auth`/`ord`); direct `:8006` thiếu `X-Internal-Key` `403`; echo `X-Request-ID` (`qa-trace-a7b92b38`); login sai 6 lần trả `[401, 401, 401, 401, 401, 429]` (`RATE_LIMIT_EXCEEDED`, `Retry-After: 60`); Audit Log RBAC (`ADMIN: 200`, còn lại `403`), chặn `DEL=405`/`PATCH=405`/`PUT=404`, ghi thật `0 → 2` (`ADMIN_CREATE_USER`, `UPDATE_USER_STATUS`). *Chưa có DB trigger (**BUG-06**)* |
| 5.4 | Cô lập DB `NFR-S08` | FAIL | `fruitstore_inventory_db`, `fruitstore_order_db`, `fruitstore_payment_db` còn `PUBLIC_CAN_CONNECT=True`; `order`/`payment` vẫn dùng user `postgres` (**BUG-02**) |
| 5.5 | Hiệu năng `NFR-P05` (`<= 2.0s`) | PASS* | `/reports/dashboard` avg `271.4ms`, p95/max `276.7ms`; 10x concurrent max `534.2ms` (wall `538.1ms`); `/auth/me` `270.8ms`, `/catalog/products` `275.5ms`, `/inventory/lots` `273.3ms`, `/orders` `271.4ms`, `/payments` `278.4ms`, `/reports/revenue?period=day` `271.6ms`, `/reports/top-products` `272.2ms`, `/reports/inventory-summary` `270.4ms`, `/reports/wastage` `306.6ms` (p95 `573.4ms`). *Chưa tính `/inventory/stock/public` bị `401` (**BUG-01**)* |
| AC-11 | Cô lập lỗi khi tắt `reporting-service` (`:8006`) | PASS* | `/reports/dashboard` trả `502 UPSTREAM_UNAVAILABLE`; `/catalog/products`, `/orders`, `/payments` `200`; tạo đơn POS `ORD-20261219-0001` & thanh toán `CASH` đều `201`. *`/inventory/stock/public` bị `401` (**BUG-01**)* |
| Unit/API | `pytest` toàn hệ thống lõi + Gateway | PASS | **98/98 passed**: `gateway` (14), `auth` (9), `catalog` (7), `inventory` (35), `order` (10), `payment` (10), `reporting` (13). `chatbot-service` (P2): 2 lỗi import `google.genai` (**BUG-07**) |
| 5.6 | Cypress E2E (`16.2.1`) | 30/35 (đợt 1) | `06_catalog_price_history.cy.ts`: **4/4**; `07_inventory_fefo.cy.ts`: **3/3**; `05_catalog_products.cy.ts`: **12/13** (**TEST-01**); `03_users_profile.cy.ts`: **5/6** (**BUG-04**); `08_sprint3_e2e.cy.ts`: đợt 1 **6/9** (đã chỉnh `TC_S3_03`, `TC_S3_04` khớp UI thật; **cập nhật kết quả chạy lại Bước 1 tại đây**) |

## 2. Số liệu KPI sau Sync (`2026-12-19`)

- `today_revenue`: `975.500,00` đ | `today_orders`: `7` | `avg_order_value`: `162.583,33` đ
- `low_stock_count`: `1` | `expiring_soon_count`: `3` | `today_wastage_cost`: `226.250,00` đ
- Checkpoint `reporting-service`: 4/4 `SUCCESS` (`catalog-service`, `inventory-service`, `order-service`, `payment-service`)

## 3. Danh sách lỗi bàn giao (Bug Report)

| ID | Mức độ | Khu vực | Mô tả lỗi & bằng chứng | Đề xuất xử lý |
|---|:---:|---|---|---|
| **BUG-01** | High | Gateway (`backend/gateway/app/request_policy.py`) | `GET /api/v1/inventory/stock/public` chưa nằm trong `is_public_route()` → khách chưa đăng nhập vào `/shop` bị `401 UNAUTHORIZED` (`TC_S3_01` fail). | Bổ sung `GET /api/v1/inventory/stock/public` vào danh sách route công khai. |
| **BUG-02** | High | Hạ tầng DB (`NFR-S08`) | `fruitstore_inventory_db`, `fruitstore_order_db`, `fruitstore_payment_db` để `PUBLIC_CAN_CONNECT=True` (`catalog_user` nối được `inventory_db`, `reporting_user` nối được `order_db`); `.env` của `order`/`payment` vẫn dùng user `postgres`. | Chạy `REVOKE CONNECT ON DATABASE ... FROM PUBLIC;` cho 3 DB này và chuyển `order`/`payment` sang role riêng. |
| **BUG-03** | Medium | Gateway / Reporting Sync | `POST /api/v1/reports/sync` qua Gateway bị cắt `502` ở ngưỡng `15.0s`, trong khi sync thẳng `:8006` hoàn tất `200` trong `42.75s`. Nguyên nhân đo được: độ trễ fallback IPv6 `localhost` trên Windows (`~92.8–102.9ms` avg, lần đầu `272.2–303.1ms` so với `~2.9–3.2ms` trên `127.0.0.1`) + gọi tuần tự chi tiết đơn hàng. | Dùng `127.0.0.1` trong URL service cục bộ, tái sử dụng `httpx.AsyncClient` khi fetch hàng loạt và/hoặc tăng timeout riêng cho route sync. |
| **BUG-04** | Medium | Frontend / Profile (`FR-A04`) | `TC_FR-A04_01`: cập nhật họ tên hiện toast thành công nhưng sau `cy.reload()`, ô `#profile-name` quay về `'Khách Hàng Test Hồ Sơ'` thay vì `'Khách Hàng Đã Cập Nhật'`. | Kiểm tra đồng bộ `localStorage` (`fruitstore_user`) sau `PATCH /auth/me` hoặc gọi lại `GET /auth/me` khi khởi tạo `/profile`. |
| **BUG-05** | Medium | Cypress Config | `frontend/cypress/support/constants.ts` ghi `adminPassword: 'admin123'` lệch với `Admin@123`, dễ gây fail và khóa tài khoản `admin` khi chạy `02`/`04`. | Đồng bộ lại `adminPassword` hoặc cấu hình ngoài repo. |
| **BUG-06** | Low | Auth DB (`FR-H01`, `NFR-S11`) | `auth_audit_logs` hiện chỉ chặn sửa/xoá ở tầng API (`DEL`/`PATCH` `405`, `PUT` `404`), chưa có PostgreSQL trigger (`triggers: []`). | Bổ sung trigger chặn `UPDATE`/`DELETE` ở tầng DB nếu cần bất biến tuyệt đối. |
| **BUG-07** | Low | Hạ tầng Script (`AC-27`) | `run_backend.bat` trỏ sai `backend\.venv` thay vì `.venv` gốc; `.venv` chưa cài `google-genai` khiến `chatbot-service` (P2) lỗi import 2 file test. | Sửa đường dẫn `.venv` trong `run_backend.bat`; ghi chú dependency riêng cho P2 `chatbot-service`. |
| **TEST-01** | Low | Cypress cũ (`05_catalog_products.cy.ts`) | `TC_FR-B01_01` vẫn kỳ vọng câu `"Chưa có dữ liệu doanh thu để hiển thị"` trên `/dashboard`, không còn đúng ở Sprint 3. | Cập nhật assertion theo UI Sprint 3 có số liệu thật. |

## 4. Phạm vi chưa chạy & dữ liệu test phát sinh

- **3 spec Cypress cũ chưa chạy:** `01_auth_register.cy.ts` (tránh chạm `REGISTER_RATE_LIMIT_MAX=10/60s`), `02_auth_login.cy.ts` và `04_users_admin.cy.ts` (tránh khóa `admin@fruitstore.com` 15 phút do **BUG-05**).
- **Dữ liệu phát sinh trong lúc test:** đơn POS `ORD-20261219-0001` kèm thanh toán `CASH` (bài `AC-11`), tài khoản `INACTIVE` `qa-audit-9f9acb@example.com` (test Audit Log), tài khoản tạo tạm bởi `03_users_profile.cy.ts`.

## 5. Tài liệu & script QA bàn giao trên nhánh `test/sprint3-e2e`

- `scripts/seed_all_6_dbs.py`
- `scripts/qa_sprint3_live.py`
- `frontend/cypress/e2e/08_sprint3_e2e.cy.ts`
- `docs/testing/QA_REPORT_SPRINT3.md`