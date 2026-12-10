# Hợp Đồng DTO & API — Sprint 2: Order Service (:8004) & Payment Service (:8005)

> **Người chốt hợp đồng:** TV1 (Tech Lead & Hạ tầng Order/Gateway)
> **Áp dụng cho:** TV2 (`order-service`), TV3 (`payment-service`), TV4 (`frontend`), TV5 (`seed & QA/E2E`)
> **Mục đích:** Thống nhất 100% đường dẫn, kiểu dữ liệu, payload request/response, mã lỗi và ma trận RBAC trước khi các thành viên tách nhánh phát triển song song, tránh lệch DTO và merge conflict.

---

## 1. Quy Ước Chung Toàn Hệ Thống

1. **Định tuyến qua API Gateway (`http://localhost:8000`)**
   - `/api/v1/orders` và `/api/v1/orders/*` → `order-service` (`http://localhost:8004`)
   - `/api/v1/customers` và `/api/v1/customers/*` → `order-service` (`http://localhost:8004`)
   - `/api/v1/payments` và `/api/v1/payments/*` → `payment-service` (`http://localhost:8005`)
   - Route công khai (không bắt buộc JWT):
     - `GET /api/v1/orders/health`
     - `GET /api/v1/payments/health`
     - `POST /api/v1/payments/callback` (webhook mô phỏng từ cổng thanh toán)
   - Route nội bộ bị **Gateway chặn (`403 FORBIDDEN_INTERNAL_ROUTE`)** từ bên ngoài:
     - `/api/v1/orders/internal/*`
     - `/api/v1/payments/internal/*`
     *(Chỉ các microservice gọi trực tiếp nhau kèm `X-Internal-Key`.)*

2. **Kiểu dữ liệu bắt buộc (`NFR-K04`)**
   - **Khóa chính / Tham chiếu:** `UUID` (chuỗi UUID v4).
   - **Tiền tệ (VNĐ):** `NUMERIC(14, 2)` trong DB, `Decimal` trong Pydantic/Python, serialize JSON dạng chuỗi 2 chữ số thập phân (VD: `"162500.00"`). **Cấm dùng `float`**.
   - **Khối lượng / Số lượng:** `NUMERIC(10, 3)` trong DB, `Decimal` trong Python, serialize JSON dạng chuỗi (VD: `"2.500"`).
   - **Thời gian:** ISO-8601 UTC (`2026-12-10T08:00:00Z`).

3. **Headers tiêu chuẩn**
   - `Authorization: Bearer <access_token>` (từ Frontend → Gateway).
   - `X-Request-ID`: Gateway sinh mới nếu chưa có, các service chuyển tiếp và trả lại trong response header (`NFR-O01`).
   - `Idempotency-Key`: Bắt buộc với các thao tác tạo đơn (`POST /orders`), tạo thanh toán (`POST /payments`), hoàn tiền (`POST /payments/{id}/refund`). Chấp nhận qua header `Idempotency-Key` (ưu tiên) hoặc field `idempotency_key` trong body.
   - `X-Internal-Key`: Bắt buộc ở mọi endpoint nghiệp vụ nội bộ (`403 FORBIDDEN_DIRECT_ACCESS` nếu thiếu/sai).
   - `X-User-Id`, `X-User-Role`: Do Gateway gắn sau khi xác thực JWT.

4. **Định dạng lỗi thống nhất**
   ```json
   {
     "code": "INSUFFICIENT_STOCK",
     "message": "Số lượng tồn kho khả dụng không đủ.",
     "details": {}
   }
   ```

---

## 2. Order Service (`:8004`) — DTO & Endpoints (TV2 triển khai trong `app/schemas/order.py`)

### 2.1. Enum giá trị hợp lệ (khớp `CHECK` constraints trong DB)
- `OrderChannel`: `"POS" | "ONLINE"`
- `OrderStatus`: `"PENDING_PAYMENT" | "PAID" | "PROCESSING" | "SHIPPING" | "COMPLETED" | "CANCELLED" | "EXPIRED"`
- `OrderPaymentStatus`: `"UNPAID" | "PAID" | "FAILED" | "REFUNDED"`

### 2.2. Luồng chuyển trạng thái đơn hàng hợp lệ (BR / mục 2.6)
- `PENDING_PAYMENT` → `PAID`, `CANCELLED`, `EXPIRED`
- `PAID` → `PROCESSING`, `COMPLETED`, `CANCELLED`
- `PROCESSING` → `SHIPPING`, `COMPLETED`, `CANCELLED`
- `SHIPPING` → `COMPLETED`, `CANCELLED`
- `COMPLETED`, `CANCELLED`, `EXPIRED`: trạng thái kết thúc (sai luồng trả `400 INVALID_STATUS_TRANSITION`).

### 2.3. Khách hàng & Địa chỉ (`FR-D04`, mục 2.2)

#### `GET /api/v1/customers?search=&page=1&limit=20`
- Quyền: `STAFF`, `MANAGER`, `ADMIN`.
- Response `200`:
```json
{
  "items": [
    {
      "id": "uuid",
      "user_id": null,
      "full_name": "Nguyễn Minh Anh",
      "phone": "0901234567",
      "email": "anh@example.com",
      "loyalty_points": 120,
      "addresses": [],
      "created_at": "2026-12-10T08:00:00Z",
      "updated_at": "2026-12-10T08:00:00Z"
    }
  ],
  "total": 1,
  "page": 1,
  "limit": 20,
  "pages": 1
}
```

#### `POST /api/v1/customers`
- Quyền: `STAFF`, `MANAGER`, `ADMIN`, `CUSTOMER`.
- Request:
```json
{
  "full_name": "Nguyễn Minh Anh",
  "phone": "0901234567",
  "email": "anh@example.com",
  "user_id": null
}
```
- Lỗi trùng SĐT: `409 PHONE_ALREADY_EXISTS`.

#### `POST /api/v1/customers/{customer_id}/addresses`
- Quyền: `STAFF`, `MANAGER`, `ADMIN`, `CUSTOMER` (chỉ địa chỉ của mình).
- Request:
```json
{
  "recipient_name": "Nguyễn Minh Anh",
  "recipient_phone": "0901234567",
  "address_line": "123 Lê Lợi",
  "ward": "Phường Bến Thành",
  "district": "Quận 1",
  "city": "TP.HCM",
  "is_default": true
}
```

### 2.4. Đơn hàng (`FR-D01..D09`, `D11`, mục 2.3–2.7)

#### `POST /api/v1/orders`
- Quyền: `STAFF`, `MANAGER`, `ADMIN` (tạo đơn `POS`/`ONLINE`), `CUSTOMER` (chỉ tạo đơn `ONLINE` của mình).
- Header: `Idempotency-Key: <unique-key>` (nếu gọi lại cùng key → trả về đúng đơn hàng đã tạo, không giữ kho 2 lần).
- Request:
```json
{
  "channel": "POS",
  "customer_id": null,
  "discount_amount": "0.00",
  "shipping_fee": "0.00",
  "shipping_address_snapshot": null,
  "note": "Khách mua tại quầy",
  "items": [
    {
      "product_id": "uuid-product-catalog",
      "quantity": "2.500"
    }
  ]
}
```
- **Luồng liên service bắt buộc của TV2:**
  1. Kiểm tra `idempotency_key` đã tồn tại → nếu có trả ngay `OrderDetailResponse` cũ.
  2. Gọi `Catalog Service` (`GET {CATALOG_SERVICE_URL}/api/v1/catalog/products/{product_id}`) để kiểm tra sản phẩm đang `ACTIVE` và lấy snapshot (`sku`, `name`, `unit`, `price`). Tính `line_total = ROUND(quantity * unit_price_snapshot, 2)`, `subtotal`, `total_amount`.
  3. Sinh trước `order_id = uuid4()`, gọi `Inventory Service` (`POST {INVENTORY_SERVICE_URL}/api/v1/inventory/reservations`) kèm header `X-Internal-Key`, `X-User-Id`, `X-User-Role: MANAGER`, `Idempotency-Key: order-{idempotency_key}` và body:
     ```json
     {
       "order_id": "uuid-order",
       "idempotency_key": "order-<idempotency_key>",
       "ttl_minutes": 15,
       "items": [{ "product_id": "uuid-product", "quantity": "2.500" }]
     }
     ```
  4. Nếu Inventory trả thiếu hàng (`400 INSUFFICIENT_STOCK` / `409`) → **KHÔNG lưu đơn**, chuyển tiếp mã `400 INSUFFICIENT_STOCK` kèm `details` thiếu sản phẩm về client.
  5. Nếu Inventory giữ hàng thành công → lưu `reservation_id = resp["id"]` vào cột `orders.reservation_id`, lưu `orders`, `order_items`, `order_status_history` (`old_status=None, new_status="PENDING_PAYMENT"`).
- Response `201` (`OrderDetailResponse`):
```json
{
  "id": "uuid",
  "order_code": "ORD-20261210-0001",
  "customer_id": null,
  "customer_name": null,
  "channel": "POS",
  "status": "PENDING_PAYMENT",
  "payment_status": "UNPAID",
  "subtotal": "162500.00",
  "discount_amount": "0.00",
  "shipping_fee": "0.00",
  "total_amount": "162500.00",
  "shipping_address_snapshot": null,
  "note": "Khách mua tại quầy",
  "idempotency_key": "pos-20261210-abc",
  "reservation_id": "uuid-reservation",
  "created_by_staff_id": "uuid-staff",
  "created_at": "2026-12-10T08:00:00Z",
  "updated_at": "2026-12-10T08:00:00Z",
  "items": [
    {
      "id": "uuid",
      "product_id": "uuid",
      "product_sku_snapshot": "XOAI-HL-01",
      "product_name_snapshot": "Xoài Cát Hòa Lộc",
      "unit_snapshot": "kg",
      "quantity": "2.500",
      "unit_price_snapshot": "65000.00",
      "line_total": "162500.00"
    }
  ],
  "status_history": [
    {
      "id": "uuid",
      "old_status": null,
      "new_status": "PENDING_PAYMENT",
      "note": "Tạo đơn hàng mới",
      "changed_by_user_id": "uuid-staff",
      "changed_at": "2026-12-10T08:00:00Z"
    }
  ]
}
```

#### `GET /api/v1/orders?channel=&status=&payment_status=&customer_id=&from_date=&to_date=&search=&page=1&limit=20`
- Quyền: `STAFF`, `MANAGER`, `ADMIN` (xem tất cả); `CUSTOMER` (chỉ lọc theo `customer.user_id == actor.id`).
- Response `200`: `{ "items": [OrderSummaryResponse], "total": int, "page": int, "limit": int, "pages": int }`.

#### `GET /api/v1/orders/{order_id}`
- Quyền: `STAFF`, `MANAGER`, `ADMIN`; `CUSTOMER` chỉ xem đơn thuộc mình (xem đơn người khác trả `403 FORBIDDEN`).
- Response `200`: `OrderDetailResponse`.

#### `PATCH /api/v1/orders/{order_id}/status`
- Quyền: `STAFF`, `MANAGER`, `ADMIN`.
- Request: `{ "status": "PROCESSING", "note": "Đang đóng gói" }`
- Sai luồng chuyển trạng thái → `400 INVALID_STATUS_TRANSITION`.

#### `POST /api/v1/orders/{order_id}/cancel`
- Quyền: `STAFF`, `MANAGER`, `ADMIN`, hoặc `CUSTOMER` (chỉ hủy đơn của mình khi đang `PENDING_PAYMENT`).
- Request: `{ "reason": "Khách đổi ý" }` (bắt buộc `min_length=1`, thiếu trả `422`).
- Hành động: gọi Inventory `POST /api/v1/inventory/reservations/{reservation_id}/release` nếu reservation đang `ACTIVE`, chuyển `status = "CANCELLED"`, ghi `order_status_history` kèm `reason`.

#### `POST /api/v1/orders/expire-overdue`
- Quyền: `MANAGER`, `ADMIN` (hoặc gọi nội bộ kèm `X-Internal-Key`).
- Hành động: tìm các đơn `PENDING_PAYMENT` quá `ORDER_PAYMENT_TTL_MINUTES` (15 phút), gọi release reservation bên Inventory, chuyển `status = "EXPIRED"`, ghi `order_status_history`.
- Response `200`: `{ "expired_count": 2, "expired_order_ids": ["uuid1", "uuid2"] }`.

---

## 3. Hợp Đồng Nội Bộ Order ↔ Payment (Mục 2.8 — RẤT QUAN TRỌNG)

Các endpoint sau chạy tại `order-service` (`http://localhost:8004`), **chỉ yêu cầu `X-Internal-Key`** (không đi qua Gateway; Gateway chặn `/api/v1/orders/internal/*` với mã `403`).

### 3.1. `POST /api/v1/orders/internal/{order_id}/mark-paid`
Payment Service gọi ngay khi giao dịch thanh toán chuyển sang `SUCCEEDED` (từ `/confirm` hoặc `/callback`).
- Headers: `X-Internal-Key`, `X-Request-ID`
- Request:
```json
{
  "payment_id": "uuid-payment",
  "amount": "162500.00",
  "method": "CASH",
  "provider_transaction_id": "TXN-20261210-001",
  "paid_at": "2026-12-10T08:01:00Z",
  "performed_by_user_id": "uuid-staff-or-null"
}
```
- Xử lý Idempotent bên Order Service:
  1. Nếu đơn đã `payment_status == "PAID"` → trả `200` với trạng thái hiện tại (idempotent, không commit kho lần 2).
  2. Gọi Inventory `POST /api/v1/inventory/reservations/{order.reservation_id}/commit` (trừ tồn kho thực theo FEFO & sinh `SALE_OUT`).
  3. Cập nhật `payment_status = "PAID"`, `status = "PAID"` (ghi `order_status_history` với `note` chứa `payment_id` và `method`).
- Response `200`: `OrderDetailResponse`.

### 3.2. `POST /api/v1/orders/internal/{order_id}/mark-failed`
Payment Service gọi khi giao dịch thanh toán chuyển sang `FAILED`.
- Headers: `X-Internal-Key`, `X-Request-ID`
- Request:
```json
{
  "payment_id": "uuid-payment",
  "reason": "Khách hủy giao dịch trên cổng thanh toán",
  "performed_by_user_id": null
}
```
- Xử lý Idempotent bên Order Service:
  1. Nếu đơn đã `payment_status == "PAID"` → trả `409 ORDER_ALREADY_PAID` (không cho ghi đè đơn đã thu tiền).
  2. Nếu đơn đã `payment_status == "FAILED"` → trả `200` idempotent.
  3. Gọi Inventory `POST /api/v1/inventory/reservations/{order.reservation_id}/release` để giải phóng tồn kho đang giữ.
  4. Cập nhật `payment_status = "FAILED"`, `status = "CANCELLED"` (hoặc giữ lịch sử rõ lý do), ghi `order_status_history`.
- Response `200`: `OrderDetailResponse`.

### 3.3. `POST /api/v1/orders/internal/{order_id}/mark-refunded` (Bổ trợ cho hoàn tiền toàn phần)
- Request: `{ "payment_id": "uuid-payment", "refund_id": "uuid-refund", "amount": "162500.00", "reason": "..." }`
- Cập nhật `payment_status = "REFUNDED"`, ghi `order_status_history`.

### 3.4. `GET /api/v1/orders/internal/{order_id}` (Payment tra cứu thông tin đơn để xác thực số tiền & `order_code`)
- Headers: `X-Internal-Key`, `X-Request-ID`
- Response `200`: `OrderDetailResponse` (giúp Payment Service kiểm tra `order_id` tồn tại, lấy `order_code` và `total_amount` đúng thực tế từ Order DB).

---

## 4. Payment Service (`:8005`) — DTO & Endpoints (TV3 triển khai)

### 4.1. Enum giá trị hợp lệ (khớp `05_payment_schema.sql`)
- `PaymentMethod`: `"CASH" | "BANK_QR" | "VNPAY_MOCK" | "MOMO_MOCK"`
- `PaymentStatus`: `"PENDING" | "SUCCEEDED" | "FAILED" | "REFUNDED"`
- `RefundStatus`: `"PENDING" | "SUCCEEDED" | "FAILED"`
- `PaymentEventType`: `"CREATED" | "CALLBACK_RECEIVED" | "SUCCEEDED" | "FAILED" | "REFUNDED"`

### 4.2. Endpoints chính (`FR-E01..E06`, mục 3.4–3.8)

#### `GET /api/v1/payments/health`
- Response `200`: `{ "status": "healthy", "service": "payment-service", "database": "fruitstore_payment_db" }` (`503 DB_UNAVAILABLE` khi DB lỗi).

#### `POST /api/v1/payments`
- Quyền: `STAFF`, `MANAGER`, `ADMIN`, `CUSTOMER`.
- Header: `Idempotency-Key` (bắt buộc; gọi lặp cùng key trả lại giao dịch cũ).
- Request:
```json
{
  "order_id": "uuid-order",
  "order_code": "ORD-20261210-0001",
  "amount": "162500.00",
  "method": "BANK_QR"
}
```
*(Tuyệt đối không nhận hay lưu số thẻ ngân hàng thật — `NFR-K06`.)*
- Response `201` (`PaymentResponse`):
```json
{
  "id": "uuid-payment",
  "order_id": "uuid-order",
  "order_code": "ORD-20261210-0001",
  "amount": "162500.00",
  "method": "BANK_QR",
  "status": "PENDING",
  "idempotency_key": "pay-order-001",
  "provider_transaction_id": null,
  "paid_at": null,
  "created_at": "2026-12-10T08:00:10Z",
  "updated_at": "2026-12-10T08:00:10Z",
  "qr_url": "https://img.vietqr.io/image/VCB-1029384756-compact2.png?amount=162500&addInfo=ORD-20261210-0001",
  "qr_content": "FRUITSTORE|ORD-20261210-0001|162500.00",
  "refunds": [],
  "events": [
    {
      "id": "uuid",
      "event_type": "CREATED",
      "provider_event_id": null,
      "raw_payload": {},
      "created_at": "2026-12-10T08:00:10Z"
    }
  ]
}
```

#### `POST /api/v1/payments/{payment_id}/confirm`
- Quyền: `STAFF`, `MANAGER`, `ADMIN`.
- Idempotent: xác nhận thu tiền (VD: `CASH` hoặc xác nhận đã nhận tiền `BANK_QR`), chuyển `status = "SUCCEEDED"`, đặt `paid_at`, ghi event `SUCCEEDED`, gọi Order `POST /api/v1/orders/internal/{order_id}/mark-paid`. Gọi lặp trả `200` bản ghi `SUCCEEDED` cũ.
- Request (tùy chọn): `{ "provider_transaction_id": "CASH-20261210-001" }`.

#### `POST /api/v1/payments/callback`
- Quyền: Công khai qua Gateway (webhook mô phỏng từ cổng thanh toán).
- Idempotent theo `provider_event_id` và `provider_transaction_id` — callback lặp chỉ có đúng **1** giao dịch `SUCCEEDED` cho mỗi `order_id` (`uq_payments_order_succeeded`).
- Request:
```json
{
  "payment_id": "uuid-payment",
  "provider_event_id": "EVT-VNPAY-20261210-001",
  "provider_transaction_id": "VNPAY-99887766",
  "status": "SUCCEEDED",
  "reason": null,
  "raw_payload": {}
}
```
- Nếu `status == "SUCCEEDED"` → gọi Order `mark-paid`. Nếu `status == "FAILED"` → gọi Order `mark-failed`.

#### `POST /api/v1/payments/{payment_id}/refund`
- Quyền: **CHỈ `MANAGER`, `ADMIN`** (`STAFF` và `CUSTOMER` bị từ chối `403 FORBIDDEN`).
- Header: `Idempotency-Key` (bắt buộc).
- Request:
```json
{
  "amount": "50000.00",
  "reason": "Trái cây bị dập khi giao hàng"
}
```
- Quy tắc kiểm tra:
  - Thiếu hoặc rỗng `reason` → `422 VALIDATION_ERROR`.
  - Giao dịch gốc chưa `SUCCEEDED` → `400 PAYMENT_NOT_REFUNDABLE`.
  - `amount <= 0` → `422`; `tổng đã hoàn + amount > payment.amount` → `400 REFUND_EXCEEDS_PAID`.
  - Khi tổng đã hoàn bằng `payment.amount` → cập nhật `payments.status = "REFUNDED"` và gọi Order `mark-refunded`.
- Response `201`: `RefundResponse`.

#### `GET /api/v1/payments?order_id=&status=&method=&from_date=&to_date=&page=1&limit=20`
- Quyền: `STAFF`, `MANAGER`, `ADMIN`.
- Response `200`: `{ "items": [PaymentSummaryResponse], "total": int, "page": int, "limit": int, "pages": int }`.

#### `GET /api/v1/payments/{payment_id}`
- Quyền: `STAFF`, `MANAGER`, `ADMIN`.
- Response `200`: `PaymentResponse` (kèm danh sách `refunds` và `events`).

---

## 5. Ma Trận Phân Quyền RBAC Tổng Hợp (Cho TV2, TV3, TV4, TV5)

| Chức năng / Endpoint | `CUSTOMER` | `STAFF` | `WAREHOUSE` | `MANAGER` | `ADMIN` |
|---|:---:|:---:|:---:|:---:|:---:|
| Tra cứu/tạo khách hàng (`GET/POST /customers`) | Tạo/xem bản thân | Có | Không | Có | Có |
| Tạo đơn POS (`POST /orders`, `channel=POS`) | Không (403) | Có | Không | Có | Có |
| Tạo đơn Online (`POST /orders`, `channel=ONLINE`) | Có | Có | Không | Có | Có |
| Xem danh sách/chi tiết đơn (`GET /orders*`) | Chỉ đơn của mình | Tất cả | Không | Tất cả | Tất cả |
| Chuyển trạng thái đơn (`PATCH /orders/{id}/status`) | Không (403) | Có | Không | Có | Có |
| Hủy đơn (`POST /orders/{id}/cancel`) | Đơn mình (chưa TT) | Có | Không | Có | Có |
| Tạo giao dịch thanh toán (`POST /payments`) | Đơn của mình | Có | Không | Có | Có |
| Xác nhận thanh toán (`POST /payments/{id}/confirm`) | Không (403) | Có | Không | Có | Có |
| Xem danh sách/chi tiết giao dịch (`GET /payments*`) | Không (403) | Có | Không | Có | Có |
| Hoàn tiền (`POST /payments/{id}/refund`) | Không (403) | **Không (403)** | Không (403) | **Có** | **Có** |
| Route FE `/pos` | Không | Có | Không | Có | Có |
| Route FE `/orders` | Không (dùng `/shop` Sprint 3) | Có | Không | Có | Có |
| Route FE `/payments` | Không | Xem/Xác nhận | Không | Có (+Refund) | Có (+Refund) |
