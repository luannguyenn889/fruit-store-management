# FruitStore Management System — Hệ Thống Quản Lý Bán Lẻ & Kho Nông Sản

Hệ thống quản lý cửa hàng bán lẻ trái cây tươi theo kiến trúc hướng dịch vụ (**SOA** — Service-Oriented Architecture), áp dụng nguyên tắc **Database-per-Service**, xây dựng bằng **FastAPI**, **PostgreSQL** và **Angular 21**.

---

## 1. Cấu trúc Kiến trúc Hệ thống

```mermaid
flowchart LR
  FE["Angular UI :4200<br/>(/shop, /pos, /orders, /inventory, /reports, /dashboard)"] --> GW["API Gateway :8000<br/>(Reverse Proxy, JWT, Rate Limit, X-Request-ID)"]
  GW -- "/api/v1/auth/*" --> AUTH["Auth Service :8001"]
  GW -- "/api/v1/catalog/*" --> CAT["Catalog Service :8002"]
  GW -- "/api/v1/inventory/*" --> INV["Inventory Service :8003"]
  GW -- "/api/v1/orders/*, /customers/*" --> ORD["Order Service :8004"]
  GW -- "/api/v1/payments/*" --> PAY["Payment Service :8005"]
  GW -- "/api/v1/reports/*" --> REP["Reporting Service :8006"]
  GW -- "/api/v1/chatbot/*" --> CHAT["Chatbot Service :8007"]
  AUTH --> DBA[("fruitstore_auth_db")]
  CAT --> DBC[("fruitstore_catalog_db")]
  INV --> DBI[("fruitstore_inventory_db")]
  ORD --> DBO[("fruitstore_order_db")]
  PAY --> DBP[("fruitstore_payment_db")]
  REP --> DBR[("fruitstore_reporting_db")]
  CHAT --> DBCH[("fruitstore_chatbot_db")]
```

| Thành phần | Cổng | Đường dẫn Swagger Docs / URL | Database sở hữu |
|---|---|---|---|
| **API Gateway** | `8000` | http://localhost:8000/docs | Không dùng database |
| **Auth Service** | `8001` | http://localhost:8001/docs | `fruitstore_auth_db` |
| **Catalog Service** | `8002` | http://localhost:8002/docs | `fruitstore_catalog_db` |
| **Inventory Service** | `8003` | http://localhost:8003/docs | `fruitstore_inventory_db` |
| **Order Service** | `8004` | http://localhost:8004/docs | `fruitstore_order_db` |
| **Payment Service** | `8005` | http://localhost:8005/docs | `fruitstore_payment_db` |
| **Reporting Service** | `8006` | http://localhost:8006/docs | `fruitstore_reporting_db` |
| **Chatbot Service** *(mở rộng)* | `8007` | http://localhost:8007/docs | `fruitstore_chatbot_db` |
| **Frontend Angular** | `4200` | http://localhost:4200 | — |

---

## 2. Hướng Dẫn Cài Đặt & Chạy Hệ Thống Từ Đầu

### Bước 1: Khởi tạo Database & DB Role (Chỉ làm 1 lần)
Mở **pgAdmin 4** (hoặc `psql` bằng tài khoản `postgres`), mở Query Tool tại database `postgres` và chạy script khởi tạo tại:
- [`docs/databases/00_init_all_databases.sql`](docs/databases/00_init_all_databases.sql) (tạo DB roles và các database cô lập `fruitstore_*_db` theo `NFR-S08`).
- Trên từng database mới tạo, bật extension UUID (`CREATE EXTENSION IF NOT EXISTS "pgcrypto";`) và cấp quyền schema `public` cho DB role sở hữu tương ứng.

### Bước 2: Chạy Migration (Alembic) & Nạp Dữ Liệu Mẫu (Seed Data)
Mở terminal (**PowerShell**) tại thư mục gốc `d:\fruit-store-management`:

```powershell
# Chạy Alembic migration cho tất cả 7 services
foreach ($svc in @("auth-service","catalog-service","inventory-service","order-service","payment-service","reporting-service","chatbot-service")) {
    Push-Location "backend\services\$svc"
    ..\..\.venv\Scripts\alembic.exe upgrade head
    Pop-Location
}

# Nạp dữ liệu mẫu cho Auth, Catalog và Inventory
foreach ($svc in @("auth-service","catalog-service","inventory-service")) {
    Push-Location "backend\services\$svc"
    ..\..\.venv\Scripts\python.exe -m app.scripts.seed
    Pop-Location
}
```

### Bước 3: Khởi Động Toàn Bộ Ứng Dụng
Tại thư mục gốc, chạy:

```powershell
.\run_all.bat
```

Lệnh sẽ tự động mở các cửa sổ terminal riêng cho toàn bộ **7 Backend Services**, **API Gateway (:8000)** và **Angular Frontend (:4200)**.
> Nếu chỉ chạy riêng Backend, dùng `.\run_backend.bat`; nếu chỉ chạy riêng Frontend, dùng `.\run_frontend.bat`.

---

## 3. Tài Khoản Mẫu Đăng Nhập Hệ Thống

| Vai trò (Role) | Email | Mật khẩu | Phạm vi quyền hạn |
|---|---|---|---|
| **Quản trị viên (ADMIN)** | `admin@fruitstore.com` | `admin123` *(hoặc `Admin@123`)* | Toàn quyền cấu hình hệ thống, nhân sự & Audit Log |
| **Quản lý (MANAGER)** | `manager@fruitstore.com` | `Manager@123` | Quản lý sản phẩm, giá, kho, đơn hàng, hoàn tiền & báo cáo |
| **Thu ngân (STAFF)** | `staff@fruitstore.com` | `Staff@123` | Bán hàng tại quầy POS, xử lý đơn hàng & thu tiền |
| **Thủ kho (WAREHOUSE)** | `warehouse@fruitstore.com` | `Warehouse@123` | Nhập hàng NCC, quản lý lô FEFO, hao hụt & tồn kho |

---

## 4. Chạy Kiểm Thử Tự Động (Automated Tests)

```powershell
# Frontend TypeScript check
cd frontend; npx tsc --noEmit; cd ..

# Backend Unit & API Tests từng service
backend\.venv\Scripts\pytest.exe -c backend\services\auth-service\pytest.ini backend\services\auth-service\tests\ -q
backend\.venv\Scripts\pytest.exe -c backend\services\catalog-service\pytest.ini backend\services\catalog-service\tests\ -q
backend\.venv\Scripts\pytest.exe -c backend\services\inventory-service\pytest.ini backend\services\inventory-service\tests\ -q
backend\.venv\Scripts\pytest.exe -c backend\services\order-service\pytest.ini backend\services\order-service\tests\ -q
backend\.venv\Scripts\pytest.exe -c backend\services\payment-service\pytest.ini backend\services\payment-service\tests\ -q
backend\.venv\Scripts\pytest.exe -c backend\services\reporting-service\pytest.ini backend\services\reporting-service\tests\ -q
backend\.venv\Scripts\pytest.exe -c backend\services\chatbot-service\pytest.ini backend\services\chatbot-service\tests\ -q

# API Gateway Tests
Push-Location backend\gateway; ..\.venv\Scripts\python.exe -m pytest tests\ -q; Pop-Location
```
