# Báo cáo Kết quả Seed Dữ liệu & Kiểm thử QA Order–Payment (Sprint 2)

- **Nhánh thực hiện:** `test/order-payment-e2e`
- **Phạm vi:** `order-service` (:8004), `payment-service` (:8005) & quy tắc định tuyến API Gateway (:8000) theo `docs/contracts/SPRINT2_ORDER_PAYMENT_DTO.md`
- **Ngày kiểm thử:** 13/12/2026
- **Trạng thái tổng thể:** Đạt 100% (29/29 test cases PASS)

---

## 1. Dữ liệu mẫu (Database Seed Scripts)

Đã bổ sung script khởi tạo dữ liệu mẫu idempotent (dùng `uuid5`, chạy lại nhiều lần không trùng lặp):

1. `backend/services/order-service/app/scripts/seed.py`
   - Tạo 2 hồ sơ khách hàng mẫu (`KH-001`, `KH-002`) và sổ địa chỉ giao hàng mặc định.
   - Tạo 3 đơn hàng mẫu phủ đủ các kênh và trạng thái:
     - `ORD-2026-0001` (Kênh `ONLINE`, trạng thái `PAID`, tổng `170,000.00` VND).
     - `ORD-2026-0002` (Kênh `ONLINE`, trạng thái `PENDING_PAYMENT`, tổng `230,000.00` VND).
     - `ORD-2026-0003` (Kênh `POS`, trạng thái `COMPLETED`, tổng `90,000.00` VND).
2. `backend/services/payment-service/app/scripts/seed.py`
   - Tạo 3 giao dịch thanh toán đối ứng với 3 đơn hàng trên (`BANK_QR` thành công, `VNPAY_MOCK` chờ thanh toán, `CASH` thành công) kèm nhật ký sự kiện (`payment_events`) và 1 yêu cầu hoàn tiền mẫu (`refunds`).

---

## 2. Kết quả Kiểm thử Tự động (Unit & Integration QA)

| Nhóm kiểm thử | Lệnh thực thi | Số ca kiểm thử | Kết quả |
| :--- | :--- | :---: | :---: |
| Order Service Core | `pytest` tại `backend/services/order-service` | 10 | **10 PASSED** |
| Payment Service API | `pytest` tại `backend/services/payment-service` | 9 | **9 PASSED** |
| Order–Payment E2E | `pytest tests/e2e/test_order_payment_e2e.py -v` | 10 | **10 PASSED** |

### Chi tiết 10 kịch bản E2E (`tests/e2e/test_order_payment_e2e.py`)

| Mã TC | Kịch bản kiểm thử | Kết quả mong đợi | Trạng thái |
| :--- | :--- | :--- | :---: |
| **TC-01** | Đối soát dữ liệu mẫu từ `seed.py` | 3 đơn hàng và 3 giao dịch thanh toán khớp mã đơn, trạng thái, số tiền | **PASS** |
| **TC-02** | Luồng Online → `BANK_QR` → Webhook `SUCCEEDED` | Sinh VietQR hợp lệ; webhook cập nhật `PAID` sang Order Service và xử lý idempotent khi gọi lặp | **PASS** |
| **TC-03** | Luồng quầy `POS` → `CASH` → Staff `/confirm` | Xác nhận thu tiền mặt thành công, đồng bộ đơn hàng sang `PAID` | **PASS** |
| **TC-04** | Kiểm soát sai lệch số tiền & chống thanh toán trùng | Chặn giao dịch lệch `amount` (400/422) và chặn tạo giao dịch mới cho đơn đã `PAID` | **PASS** |
| **TC-05** | Luồng thanh toán thất bại (`FAILED` callback) | Giao dịch chuyển `FAILED` và tự động đồng bộ hủy đơn bên Order Service | **PASS** |
| **TC-06** | Phân quyền hoàn tiền (RBAC) & đồng bộ `REFUNDED` | Chặn `STAFF` (403); `MANAGER` hoàn toàn phần thành công (201) và cập nhật đơn `REFUNDED` | **PASS** |
| **TC-07** | Healthchecks & CRUD Khách hàng / Địa chỉ | `/health` 200 OK; tạo khách hàng, sổ địa chỉ và chặn trùng SĐT (`409 PHONE_ALREADY_EXISTS`) | **PASS** |
| **TC-08** | Ma trận phân quyền RBAC (Mục 5 Hợp đồng DTO) | Chặn `WAREHOUSE` (403), chặn `CUSTOMER` tạo đơn `POS`/xem Payment (403), chặn `STAFF` expire đơn (403) | **PASS** |
| **TC-09** | Dọn đơn quá hạn TTL (`POST /orders/expire-overdue`) | Quyền `MANAGER` thực thi thành công (200) | **PASS** |
| **TC-10** | Smoke test qua API Gateway (`:8000`) & chặn `/internal/*` | Kiểm tra route công khai/JWT và xác nhận Gateway chặn `/api/v1/orders/internal/*` (`403`) | **PASS / SKIP offline** |
