-- SCRIPT PHÂN QUYỀN SCHEMA CHO PAYMENT SERVICE (NFR-S08)
-- Chạy bằng quyền superuser `postgres` trong Query Tool của pgAdmin 4 (hoặc psql)
-- TẠI DATABASE `fruitstore_payment_db`:
--   (Lưu ý: `docs/databases/00_init_all_databases.sql` đã tạo role `payment_user`
--    và database `fruitstore_payment_db`, chỉ cần cấp quyền schema public tương tự
--    như auth_user, catalog_user, inventory_user và order_user.)

CREATE EXTENSION IF NOT EXISTS "pgcrypto";
GRANT ALL ON SCHEMA public TO payment_user;
GRANT ALL PRIVILEGES ON ALL TABLES IN SCHEMA public TO payment_user;
GRANT ALL PRIVILEGES ON ALL SEQUENCES IN SCHEMA public TO payment_user;
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT ALL ON TABLES TO payment_user;
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT ALL ON SEQUENCES TO payment_user;
