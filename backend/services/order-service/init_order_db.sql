-- =============================================================================
-- SCRIPT PHÂN QUYỀN SCHEMA CHO ORDER SERVICE (NFR-S08)
-- Chạy bằng quyền superuser `postgres` trong Query Tool của pgAdmin 4 (hoặc psql)
-- TẠI DATABASE `fruitstore_order_db`:
--   (Lưu ý: `docs/databases/00_init_all_databases.sql` đã tạo role `order_user`
--    và database `fruitstore_order_db`, chỉ cần cấp quyền schema public tương tự
--    như auth_user, catalog_user và inventory_user.)
-- =============================================================================

CREATE EXTENSION IF NOT EXISTS "pgcrypto";
GRANT ALL ON SCHEMA public TO order_user;
GRANT ALL PRIVILEGES ON ALL TABLES IN SCHEMA public TO order_user;
GRANT ALL PRIVILEGES ON ALL SEQUENCES IN SCHEMA public TO order_user;
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT ALL ON TABLES TO order_user;
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT ALL ON SEQUENCES TO order_user;
