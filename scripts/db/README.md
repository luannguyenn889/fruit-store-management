# Hướng Dẫn Sao Lưu & Phục Hồi 6 Database PostgreSQL (FR-H04)

Thư mục `scripts/db/` cung cấp bộ công cụ native Windows (`pg_dump` / `pg_restore` / `psql`) để sao lưu và phục hồi **độc lập từng database** trong 6 DB của hệ thống FruitStore SOA:
1. `fruitstore_auth_db`
2. `fruitstore_catalog_db`
3. `fruitstore_inventory_db`
4. `fruitstore_order_db`
5. `fruitstore_payment_db`
6. `fruitstore_reporting_db`
*(Có thêm tùy chọn `-IncludeChatbot` cho `fruitstore_chatbot_db`.)*

---

## 1. Chuẩn bị môi trường

- Đảm bảo PostgreSQL đã cài trên máy (script tự động dò `PG_BIN_DIR`, `PATH` hoặc `C:\Program Files\PostgreSQL\*\bin`).
- Thiết lập biến môi trường tạm thời trước khi chạy (không lưu mật khẩu vào Git):

```powershell
$env:PGHOST = "localhost"
$env:PGPORT = "5432"
$env:PGUSER = "postgres"
$env:PGPASSWORD = "<mat_khau_postgres_cua_ban>"
```

---

## 2. Sao lưu (Backup)

### Sao lưu toàn bộ 6 DB lõi
```powershell
.\scripts\db\backup_all_dbs.bat
```
Kết quả được lưu vào `backups\<yyyyMMdd_HHmmss>\` gồm 6 file `.dump` (định dạng nén chuẩn `pg_dump -Fc`) và file `manifest.json` chứa kích thước & mã kiểm tra SHA-256.

### Sao lưu lẻ 1 DB (ví dụ `fruitstore_reporting_db`)
```powershell
.\scripts\db\backup_all_dbs.bat -Database fruitstore_reporting_db
```

### Sao lưu kèm Chatbot DB
```powershell
.\scripts\db\backup_all_dbs.bat -IncludeChatbot
```

---

## 3. Kiểm tra & Phục hồi (Verify & Restore)

### Kiểm tra tính toàn vẹn file dump trước khi phục hồi (không ghi đè DB)
```powershell
.\scripts\db\restore_db.bat -Database fruitstore_reporting_db -DumpFile backups\20261212_113000\fruitstore_reporting_db.dump -VerifyOnly
```

### Phục hồi độc lập 1 DB (ví dụ `fruitstore_reporting_db`)
```powershell
.\scripts\db\restore_db.bat -Database fruitstore_reporting_db -DumpFile backups\20261212_113000\fruitstore_reporting_db.dump
```
*(Truyền thêm `-Force` nếu muốn bỏ qua bước nhập `YES` xác nhận khi chạy tự động.)*

### Phục hồi toàn bộ 6 DB từ một thư mục backup
```powershell
.\scripts\db\restore_db.bat -BackupDir backups\20261212_113000 -Force
```

---

## 4. Lịch sao lưu định kỳ trên Windows Task Scheduler
- **Program/script:** `powershell.exe`
- **Arguments:** `-NoProfile -ExecutionPolicy Bypass -File "D:\fruit-store-management\scripts\db\backup_all_dbs.ps1"`
- Cấu hình xác thực qua tệp `%APPDATA%\postgresql\pgpass.conf` để không lưu mật khẩu trong lịch chạy tự động.
