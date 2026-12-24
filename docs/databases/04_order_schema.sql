-- =============================================================================
-- DATABASE SCHEMA: Order Service (fruitstore_order_db)
-- Description: Quản lý khách hàng, đơn hàng (POS & Online), chi tiết đơn và lịch sử trạng thái
-- Engine: PostgreSQL 16+
-- =============================================================================

CREATE EXTENSION IF NOT EXISTS "pgcrypto";

-- 1. Bảng Khách hàng (Customers)
CREATE TABLE IF NOT EXISTS customers (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id UUID UNIQUE, -- Tham chiếu logic tới Auth Service nếu có tài khoản
    full_name VARCHAR(150) NOT NULL,
    phone VARCHAR(20) UNIQUE,
    email VARCHAR(255),
    loyalty_points INT NOT NULL DEFAULT 0 CHECK (loyalty_points >= 0),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- 2. Bảng Sổ địa chỉ khách hàng (Customer Addresses)
CREATE TABLE IF NOT EXISTS customer_addresses (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    customer_id UUID NOT NULL REFERENCES customers(id) ON DELETE CASCADE,
    recipient_name VARCHAR(150) NOT NULL,
    recipient_phone VARCHAR(20) NOT NULL,
    address_line TEXT NOT NULL,
    ward VARCHAR(100),
    district VARCHAR(100),
    city VARCHAR(100),
    is_default BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- 3. Bảng Đơn hàng (Orders)
CREATE TABLE IF NOT EXISTS orders (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    order_code VARCHAR(40) NOT NULL UNIQUE,
    customer_id UUID REFERENCES customers(id) ON DELETE SET NULL,
    channel VARCHAR(20) NOT NULL DEFAULT 'ONLINE'
        CHECK (channel IN ('POS', 'ONLINE')),
    status VARCHAR(25) NOT NULL DEFAULT 'PENDING_PAYMENT'
        CHECK (status IN ('PENDING_PAYMENT', 'PAID', 'PROCESSING', 'SHIPPING', 'COMPLETED', 'CANCELLED', 'EXPIRED')),
    payment_status VARCHAR(20) NOT NULL DEFAULT 'UNPAID'
        CHECK (payment_status IN ('UNPAID', 'PAID', 'FAILED', 'REFUNDED')),
    subtotal NUMERIC(14, 2) NOT NULL CHECK (subtotal >= 0),
    discount_amount NUMERIC(14, 2) NOT NULL DEFAULT 0 CHECK (discount_amount >= 0),
    shipping_fee NUMERIC(14, 2) NOT NULL DEFAULT 0 CHECK (shipping_fee >= 0),
    total_amount NUMERIC(14, 2) NOT NULL CHECK (total_amount >= 0),
    shipping_address_snapshot TEXT,
    note TEXT,
    idempotency_key VARCHAR(100) NOT NULL UNIQUE,
    created_by_staff_id UUID, -- Thu ngân nếu bán qua POS
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- 4. Bảng Chi tiết từng loại trái cây trong đơn (Order Items - Snapshot giá & thông tin)
CREATE TABLE IF NOT EXISTS order_items (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    order_id UUID NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
    product_id UUID NOT NULL, -- Tham chiếu logic tới Catalog Service
    product_sku_snapshot VARCHAR(50) NOT NULL,
    product_name_snapshot VARCHAR(200) NOT NULL,
    unit_snapshot VARCHAR(20) NOT NULL DEFAULT 'kg',
    quantity NUMERIC(10, 3) NOT NULL CHECK (quantity > 0),
    unit_price_snapshot NUMERIC(14, 2) NOT NULL CHECK (unit_price_snapshot >= 0),
    line_total NUMERIC(14, 2) NOT NULL CHECK (line_total >= 0)
);

-- 5. Bảng Lịch sử chuyển trạng thái đơn (Order Status History)
CREATE TABLE IF NOT EXISTS order_status_history (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    order_id UUID NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
    old_status VARCHAR(25),
    new_status VARCHAR(25) NOT NULL,
    note TEXT,
    changed_by_user_id UUID,
    changed_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- Indexes tối ưu danh sách đơn và lọc đơn
CREATE INDEX IF NOT EXISTS idx_orders_customer_created ON orders(customer_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_orders_status_created ON orders(status, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_order_items_product ON order_items(product_id);

-- 6. Bảng Hàng đợi Transactional Outbox gửi thông báo thanh toán (IN_APP, EMAIL)
CREATE TABLE IF NOT EXISTS notification_outbox (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    event_type VARCHAR(50) NOT NULL,
    channel VARCHAR(20) NOT NULL CHECK (channel IN ('IN_APP', 'EMAIL')),
    dedupe_key VARCHAR(150) NOT NULL UNIQUE,
    order_id UUID NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
    customer_id UUID REFERENCES customers(id) ON DELETE SET NULL,
    payload JSONB NOT NULL,
    status VARCHAR(20) NOT NULL DEFAULT 'PENDING'
        CHECK (status IN ('PENDING', 'PROCESSING', 'SENT', 'FAILED', 'SKIPPED')),
    attempts INT NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    next_attempt_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    last_error TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    processed_at TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS ix_notification_outbox_pending ON notification_outbox(status, next_attempt_at);

-- 7. Bảng Thông báo in-app hiển thị trên chuông header
CREATE TABLE IF NOT EXISTS notifications (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    customer_id UUID NOT NULL REFERENCES customers(id) ON DELETE CASCADE,
    user_id UUID,
    kind VARCHAR(30) NOT NULL,
    title VARCHAR(200) NOT NULL,
    message TEXT NOT NULL,
    data JSONB,
    dedupe_key VARCHAR(150) NOT NULL UNIQUE,
    read_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS ix_notifications_user_created ON notifications(user_id, created_at DESC);

-- 8. Bảng Cấu hình giới hạn đơn hàng (singleton id = 1)
CREATE TABLE IF NOT EXISTS order_limit_settings (
    id SMALLINT PRIMARY KEY CHECK (id = 1),
    online_max_amount NUMERIC(14, 2) NOT NULL DEFAULT 10000000.00 CHECK (online_max_amount > 0),
    online_vip_max_amount NUMERIC(14, 2) NOT NULL DEFAULT 30000000.00 CHECK (online_vip_max_amount > 0),
    vip_tiers JSONB NOT NULL DEFAULT '["GOLD", "VIP"]'::jsonb,
    pos_max_amount NUMERIC(14, 2) NOT NULL DEFAULT 50000000.00 CHECK (pos_max_amount > 0),
    max_line_items INT NOT NULL DEFAULT 30 CHECK (max_line_items >= 1),
    online_max_weight_kg NUMERIC(10, 3) NOT NULL DEFAULT 50.000 CHECK (online_max_weight_kg > 0),
    max_pending_orders_per_customer INT NOT NULL DEFAULT 2 CHECK (max_pending_orders_per_customer >= 1),
    updated_by_user_id UUID,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
INSERT INTO order_limit_settings (id, vip_tiers)
VALUES (1, '["GOLD", "VIP"]'::jsonb)
ON CONFLICT (id) DO NOTHING;

