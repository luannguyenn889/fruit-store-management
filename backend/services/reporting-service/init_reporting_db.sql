-- =============================================================================
-- SCRIPT KHỞI TẠO & PHÂN QUYỀN SCHEMA CHO REPORTING SERVICE (NFR-S08)
-- Nhiệm vụ: Đảm bảo cô lập DB-per-Service cho `fruitstore_reporting_db` với role `reporting_user`.
-- HƯỚNG DẪN (chạy bằng quyền superuser `postgres` trong pgAdmin 4 hoặc psql):
--   Bước 1 (nếu chưa chạy `docs/databases/00_init_all_databases.sql`, thực thi trên DB `postgres`):
--     CREATE ROLE reporting_user LOGIN PASSWORD 'CHANGE_ME_reporting';
--     CREATE DATABASE fruitstore_reporting_db OWNER reporting_user;
--     REVOKE CONNECT ON DATABASE fruitstore_reporting_db FROM PUBLIC;
--     GRANT CONNECT ON DATABASE fruitstore_reporting_db TO reporting_user;
--
--   Bước 2: Kết nối vào database `fruitstore_reporting_db` và thực thi các lệnh bên dưới:
-- =============================================================================

CREATE EXTENSION IF NOT EXISTS "pgcrypto";
GRANT ALL ON SCHEMA public TO reporting_user;
GRANT ALL PRIVILEGES ON ALL TABLES IN SCHEMA public TO reporting_user;
GRANT ALL PRIVILEGES ON ALL SEQUENCES IN SCHEMA public TO reporting_user;
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT ALL ON TABLES TO reporting_user;
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT ALL ON SEQUENCES TO reporting_user;
