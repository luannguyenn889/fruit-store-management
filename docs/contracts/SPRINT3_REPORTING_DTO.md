# Hợp Đồng DTO & API — Sprint 3: Reporting Service (:8006) & Scheduler S9

> **Người chốt hợp đồng:** TV1 (Tech Lead & Hạ tầng Reporting / Gateway / Ops)
> **Áp dụng cho:** TV2 (`Scheduler S9 & Sync Worker`), TV3 (`Reporting APIs`), TV4 (`Frontend /dashboard & /reports`), TV5 (`Seed 6 DB & QA/E2E`)
> **Mục đích:** Thống nhất 100% đường dẫn, kiểu dữ liệu, payload request/response, múi giờ tổng hợp và ma trận phân quyền RBAC trước khi các thành viên phát triển song song, tránh lệch DTO và merge conflict.

---

## 1. Quy Ước Chung Toàn Hệ Thống

1. **Định tuyến qua API Gateway (`http://localhost:8000`)**
   - `/api/v1/reports` và `/api/v1/reports/*` → `reporting-service` (`http://localhost:8006`)
   - Route công khai (không bắt buộc JWT):
     - `GET /api/v1/reports/health`
   - Route nội bộ bị **Gateway chặn (`403 FORBIDDEN_INTERNAL_ROUTE`)** từ bên ngoài:
     - `/api/v1/reports/internal/*` *(chỉ các service/script nội bộ gọi trực tiếp kèm `X-Internal-Key`)*

2. **Kiểu dữ liệu & Múi giờ bắt buộc (`NFR-K04`)**
   - **Khóa tham chiếu:** `UUID` (chuỗi UUID v4).
   - **Tiền tệ (VNĐ):** `NUMERIC(14, 2)` trong DB, `Decimal` trong Python/Pydantic, serialize JSON dạng chuỗi 2 chữ số thập phân (VD: `"162500.00"`). **Cấm dùng `float`**.
   - **Khối lượng / Số lượng:** `NUMERIC(10, 3)` trong DB, `Decimal` trong Python, serialize JSON dạng chuỗi 3 chữ số thập phân (VD: `"2.500"`).
   - **Múi giờ báo cáo:** Toàn bộ ngày báo cáo (`report_date`, `snapshot_date`, "hôm nay", "7 ngày gần nhất") chuẩn hóa theo **`Asia/Ho_Chi_Minh`** (`UTC+7`); các mốc `synced_at`/`updated_at` lưu `TIMESTAMPTZ` UTC và serialize ISO-8601.

3. **Headers & Định dạng lỗi thống nhất**
   - Gateway gắn `X-Request-ID`, `X-Internal-Key`, `X-User-Id`, `X-User-Role`.
   - Mọi router nghiệp vụ trong `reporting-service` bắt buộc gắn `Depends(verify_internal_key)` và `Depends(require_roles(...))`.
   - Lỗi chuẩn:
     ```json
     {
       "code": "INVALID_DATE_RANGE",
       "message": "Ngày bắt đầu không được lớn hơn ngày kết thúc.",
       "details": {}
     }
     ```

4. **Nguyên tắc Cô Lập Read-Model (`AC-11`, `NFR-R04`)**
   - `reporting-service` **không JOIN/truy vấn trực tiếp** sang 5 DB nghiệp vụ khác (`NFR-S08`).
   - Dữ liệu tổng hợp đọc từ 5 bảng Read-Model trong `fruitstore_reporting_db` (hoặc đồng bộ qua HTTP API nội bộ của Catalog, Inventory, Order, Payment).
   - Khi `reporting-service` tắt hoặc lỗi, POS (`order-service`, `payment-service`, `inventory-service`) và `/shop` **vẫn phải hoạt động bình thường**, Gateway trả `502 UPSTREAM_UNAVAILABLE` cho riêng `/api/v1/reports/*`.

---

## 2. Reporting APIs — DTO & Endpoints (TV3 triển khai trong `app/schemas/report.py` & `app/api/v1/reports.py`)

### 2.1. Báo cáo Doanh thu Ngày / Tuần / Tháng (`FR-F01`)

#### `GET /api/v1/reports/revenue?period=day&from_date=2026-12-01&to_date=2026-12-12`
- **Quyền:** `MANAGER`, `ADMIN` (`WAREHOUSE`, `STAFF`, `CUSTOMER` → `403 FORBIDDEN`).
- **Query Params:**
  - `period`: `"day" | "week" | "month"` (mặc định `"day"`).
  - `from_date`, `to_date`: `date` (`YYYY-MM-DD`, mặc định 30 ngày gần nhất theo `Asia/Ho_Chi_Minh`). Nếu `from_date > to_date` → `422 VALIDATION_ERROR` hoặc `400 INVALID_DATE_RANGE`.
- **Response `200` (`RevenueReportResponse`):**
```json
{
  "period": "day",
  "from_date": "2026-12-01",
  "to_date": "2026-12-12",
  "summary": {
    "total_orders": 128,
    "pos_orders": 84,
    "online_orders": 44,
    "cancelled_orders": 6,
    "gross_revenue": "24500000.00",
    "discount_total": "650000.00",
    "net_revenue": "23850000.00"
  },
  "series": [
    {
      "bucket": "2026-12-12",
      "label": "12/12/2026",
      "total_orders": 14,
      "pos_orders": 9,
      "online_orders": 5,
      "cancelled_orders": 1,
      "gross_revenue": "3200000.00",
      "discount_total": "100000.00",
      "net_revenue": "3100000.00"
    }
  ]
}
```

### 2.2. Top sản phẩm bán chạy (`FR-F02`)

#### `GET /api/v1/reports/top-products?from_date=&to_date=&sort_by=revenue&limit=10`
- **Quyền:** `MANAGER`, `ADMIN` (`WAREHOUSE`, `STAFF`, `CUSTOMER` → `403 FORBIDDEN`).
- **Query Params:**
  - `from_date`, `to_date`: `date` (mặc định 30 ngày gần nhất).
  - `sort_by`: `"revenue" | "quantity"` (mặc định `"revenue"`).
  - `limit`: `int` (`1..50`, mặc định `10`).
- **Response `200` (`TopProductsResponse`):**
```json
{
  "from_date": "2026-11-13",
  "to_date": "2026-12-12",
  "sort_by": "revenue",
  "items": [
    {
      "product_id": "uuid",
      "product_sku": "XOAI-HL-01",
      "product_name": "Xoài Cát Hòa Lộc",
      "unit": "kg",
      "quantity_sold": "142.500",
      "revenue": "9262500.00",
      "estimated_cogs": "6412500.00",
      "gross_profit": "2850000.00"
    }
  ]
}
```

### 2.3. Tổng hợp Tồn kho & Lô sắp hết hạn (`FR-F03`)

#### `GET /api/v1/reports/inventory-summary?expiring_days=3`
- **Quyền:** `WAREHOUSE`, `MANAGER`, `ADMIN` (`STAFF`, `CUSTOMER` → `403 FORBIDDEN`).
- **Query Params:**
  - `expiring_days`: `int` (`1..30`, mặc định `3`).
- **Response `200` (`InventorySummaryResponse`):**
```json
{
  "snapshot_date": "2026-12-12",
  "expiring_days": 3,
  "total_products": 12,
  "total_remaining": "485.500",
  "total_reserved": "18.000",
  "total_available": "467.500",
  "total_inventory_value": "29450000.00",
  "expiring_soon_qty": "24.500",
  "expiring_soon_count": 3,
  "items": [
    {
      "product_id": "uuid",
      "product_name": "Xoài Cát Hòa Lộc",
      "total_remaining": "45.000",
      "total_reserved": "2.500",
      "available_qty": "42.500",
      "expiring_soon_qty": "5.000",
      "inventory_value": "2025000.00"
    }
  ],
  "expiring_soon_lots": [
    {
      "lot_id": "uuid",
      "lot_code": "LOT-20261209-01",
      "product_id": "uuid",
      "product_name": "Dâu tây Đà Lạt",
      "expiry_date": "2026-12-14",
      "days_remaining": 2,
      "remaining_quantity": "8.500",
      "unit": "kg",
      "unit_cost": "180000.00"
    }
  ]
}
```

### 2.4. Chi tiết Hao hụt & Hủy hàng (`FR-F04`)

#### `GET /api/v1/reports/wastage?from_date=&to_date=`
- **Quyền:** `WAREHOUSE`, `MANAGER`, `ADMIN` (`STAFF`, `CUSTOMER` → `403 FORBIDDEN`).
- **Response `200` (`WastageReportResponse`):**
```json
{
  "from_date": "2026-11-13",
  "to_date": "2026-12-12",
  "summary": {
    "total_expired_quantity": "12.500",
    "total_damaged_quantity": "6.000",
    "total_loss_cost": "985000.00"
  },
  "by_date": [
    {
      "report_date": "2026-12-12",
      "expired_quantity": "3.000",
      "damaged_quantity": "1.500",
      "total_loss_cost": "245000.00"
    }
  ],
  "by_product": [
    {
      "product_id": "uuid",
      "product_name": "Dâu tây Đà Lạt",
      "unit": "kg",
      "expired_quantity": "5.000",
      "damaged_quantity": "2.500",
      "total_loss_cost": "540000.00"
    }
  ]
}
```

### 2.5. Dashboard KPIs Tổng hợp (`FR-F05`, `NFR-P05`)

#### `GET /api/v1/reports/dashboard`
- **Quyền:** `WAREHOUSE`, `MANAGER`, `ADMIN` (`STAFF`, `CUSTOMER` → `403 FORBIDDEN`).
- **Lưu ý bảo mật dữ liệu theo role (`FR-H01` / RBAC):**
  - Với `MANAGER`, `ADMIN`: trả đầy đủ KPIs doanh thu, đơn mới, biểu đồ doanh thu 7 ngày, top sản phẩm 7 ngày và cảnh báo kho.
  - Với `WAREHOUSE`: trường `kpis.today_revenue`, `kpis.avg_order_value`, `revenue_7d`, `top_products_7d` trả `null` / `[]` (chỉ thấy các KPIs kho: `low_stock_count`, `expiring_soon_count`, `today_wastage_cost`, `expiring_soon_alerts`).
- **Hiệu năng (`NFR-P05`):** Thời gian phản hồi `<= 2.0s` với tập dữ liệu 30 ngày nhờ đọc trực tiếp từ Read-Model (`daily_sales_summary`, `product_sales_summary`, `wastage_summary`, `inventory_snapshots`).
- **Response `200` (`DashboardResponse`):**
```json
{
  "as_of_date": "2026-12-12",
  "has_data": true,
  "kpis": {
    "today_revenue": "3100000.00",
    "today_orders": 14,
    "avg_order_value": "221428.57",
    "low_stock_count": 2,
    "expiring_soon_count": 3,
    "today_wastage_cost": "245000.00"
  },
  "revenue_7d": [
    {
      "report_date": "2026-12-12",
      "label": "12/12",
      "net_revenue": "3100000.00",
      "total_orders": 14
    }
  ],
  "top_products_7d": [
    {
      "product_id": "uuid",
      "product_sku": "XOAI-HL-01",
      "product_name": "Xoài Cát Hòa Lộc",
      "unit": "kg",
      "quantity_sold": "42.000",
      "revenue": "2730000.00",
      "estimated_cogs": "1890000.00",
      "gross_profit": "840000.00"
    }
  ],
  "expiring_soon_alerts": [
    {
      "product_id": "uuid",
      "product_name": "Dâu tây Đà Lạt",
      "expiring_soon_qty": "8.500",
      "snapshot_date": "2026-12-12"
    }
  ],
  "sync_checkpoints": [
    {
      "source_service": "order-service",
      "last_synced_at": "2026-12-12T04:20:00Z",
      "status": "SUCCESS",
      "last_error": null
    }
  ]
}
```

---

## 3. Scheduler S9 & Đồng Bộ Read-Model (TV2 triển khai)

### 3.1. Kích hoạt đồng bộ thủ công (phục vụ Admin & QA/E2E)

#### `POST /api/v1/reports/sync` (Qua API Gateway)
- **Quyền:** `ADMIN` (hoặc `MANAGER` nếu được mở rộng — mặc định khuyến nghị `ADMIN`, `MANAGER`).
- **Response `200` (`SyncTriggerResponse`):**
```json
{
  "status": "SUCCESS",
  "synced_at": "2026-12-12T04:25:00Z",
  "days_processed": 30,
  "checkpoints": [
    {
      "source_service": "order-service",
      "last_synced_at": "2026-12-12T04:25:00Z",
      "status": "SUCCESS",
      "last_error": null
    },
    {
      "source_service": "inventory-service",
      "last_synced_at": "2026-12-12T04:25:00Z",
      "status": "SUCCESS",
      "last_error": null
    }
  ]
}
```

#### `POST /api/v1/reports/internal/sync` (Nội bộ service-to-service)
- **Bảo mật:** Chỉ yêu cầu `X-Internal-Key` (bị Gateway chặn `403 FORBIDDEN_INTERNAL_ROUTE` từ bên ngoài).
- **Response `200`:** `SyncTriggerResponse` giống trên.

#### `GET /api/v1/reports/sync/status`
- **Quyền:** `WAREHOUSE`, `MANAGER`, `ADMIN`.
- **Response `200`:** `{ "checkpoints": [SyncCheckpointItem] }`.

### 3.2. Tác vụ nền Scheduler S9 trong `app/main.py` (`lifespan`)
1. **Job dọn Reservation quá hạn TTL 15 phút (`FR-C13`, mỗi 60s):** Gọi HTTP nội bộ sang `inventory-service` kèm `X-Internal-Key` để expire các reservation `ACTIVE` quá `expires_at < NOW()`.
2. **Job hủy đơn quá hạn TTL 15 phút (`FR-D09`, mỗi 60s):** Gọi HTTP nội bộ sang `order-service` (`POST /api/v1/orders/expire-overdue`) kèm `X-Internal-Key`.
3. **Worker đồng bộ Read-Model (`FR-F06`, mỗi 5 phút):** Đọc dữ liệu từ `catalog-service`, `inventory-service`, `order-service`, `payment-service` qua HTTP API nội bộ (timeout ngắn, có `try/except`), idempotent upsert (`ON CONFLICT DO UPDATE`) vào `daily_sales_summary`, `product_sales_summary`, `wastage_summary`, `inventory_snapshots`, cập nhật trạng thái (`RUNNING`/`SUCCESS`/`FAILED`) vào `sync_checkpoints`.

---

## 4. Ma Trận Phân Quyền RBAC Tổng Hợp Sprint 3

| Chức năng / Endpoint / Route | `CUSTOMER` | `STAFF` | `WAREHOUSE` | `MANAGER` | `ADMIN` |
|---|:---:|:---:|:---:|:---:|:---:|
| Health check (`GET /api/v1/reports/health`) | Công khai | Công khai | Công khai | Công khai | Công khai |
| Báo cáo Doanh thu (`GET /reports/revenue`) | 403 | 403 | **403** | Có | Có |
| Top sản phẩm bán chạy (`GET /reports/top-products`) | 403 | 403 | **403** | Có | Có |
| Tổng hợp tồn kho (`GET /reports/inventory-summary`) | 403 | 403 | **Có** | Có | Có |
| Chi tiết hao hụt (`GET /reports/wastage`) | 403 | 403 | **Có** | Có | Có |
| Dashboard KPIs (`GET /reports/dashboard`) | 403 | 403 | KPIs kho | Full | Full |
| Kích hoạt sync (`POST /reports/sync`) | 403 | 403 | 403 | Có | Có |
| Sync nội bộ (`POST /reports/internal/sync`) | Gateway chặn 403 | Gateway chặn 403 | Gateway chặn 403 | Gateway chặn 403 | Chỉ `X-Internal-Key` |
| Route FE `/reports?tab=revenue\|top-products` | Chặn | Chặn | Ẩn tab tài chính | Có | Có |
| Route FE `/reports?tab=inventory\|wastage` | Chặn | Chặn | **Có** | Có | Có |
