@echo off
REM ============================================================================
REM MODULE: run_backend.bat
REM NHIEM VU: Khoi dong cac tien trinh Backend SOA doc lap trong cac cua so Terminal:
REM           1. Auth Service      -> http://localhost:8001/docs (fruitstore_auth_db)
REM           2. Catalog Service   -> http://localhost:8002/docs (fruitstore_catalog_db)
REM           3. Inventory Service -> http://localhost:8003/docs (fruitstore_inventory_db)
REM           4. Order Service     -> http://localhost:8004/docs (fruitstore_order_db)
REM           5. Payment Service   -> http://localhost:8005/docs (fruitstore_payment_db)
REM           6. Chatbot Service   -> http://localhost:8007/docs (AI assistant)
REM           7. API Gateway       -> http://localhost:8000/docs (Cong proxy chinh)
REM ============================================================================

echo ============================================================================
echo   KHOI DONG HE THONG BACKEND SOA FRUITSTORE (MICROSERVICES DOC LAP)
echo ============================================================================

REM 1. Khoi dong Auth Service (Cong 8001)
start "FruitStore - Auth Service (:8001)" cmd /k "color 0B && cd /d "%~dp0backend\services\auth-service" && "%~dp0backend\.venv\Scripts\python.exe" -m uvicorn app.main:app --reload --host 127.0.0.1 --port 8001"

REM 2. Khoi dong Catalog Service (Cong 8002)
start "FruitStore - Catalog Service (:8002)" cmd /k "color 0E && cd /d "%~dp0backend\services\catalog-service" && "%~dp0backend\.venv\Scripts\python.exe" -m uvicorn app.main:app --reload --host 127.0.0.1 --port 8002"

REM 3. Khoi dong Inventory Service (Cong 8003)
start "FruitStore - Inventory Service (:8003)" cmd /k "color 0D && cd /d "%~dp0backend\services\inventory-service" && "%~dp0backend\.venv\Scripts\python.exe" -m uvicorn app.main:app --reload --host 127.0.0.1 --port 8003"

REM 4. Khoi dong Order Service (Cong 8004)
start "FruitStore - Order Service (:8004)" cmd /k "color 0C && cd /d "%~dp0backend\services\order-service" && "%~dp0backend\.venv\Scripts\python.exe" -m uvicorn app.main:app --reload --host 127.0.0.1 --port 8004"

REM 5. Khoi dong Payment Service (Cong 8005)
if exist "%~dp0backend\services\payment-service\app\main.py" (
    start "FruitStore - Payment Service (:8005)" cmd /k "color 09 && cd /d "%~dp0backend\services\payment-service" && "%~dp0backend\.venv\Scripts\python.exe" -m uvicorn app.main:app --reload --host 127.0.0.1 --port 8005"
) else (
    echo [BO QUA] Payment Service (:8005) chua duoc khoi tao boi TV3 (thieu backend\services\payment-service\app\main.py).
)

REM 6. Khoi dong Chatbot Service (Cong 8007)
if exist "%~dp0backend\services\chatbot-service\app\main.py" (
    start "FruitStore - Chatbot Service (:8007)" cmd /k "color 0F && cd /d "%~dp0backend\services\chatbot-service" && "%~dp0backend\.venv\Scripts\python.exe" -m uvicorn app.main:app --reload --host 127.0.0.1 --port 8007"
)

REM 7. Khoi dong API Gateway (Cong 8000)
start "FruitStore - API Gateway (:8000)" cmd /k "color 0A && cd /d "%~dp0backend\gateway" && "%~dp0backend\.venv\Scripts\python.exe" -m uvicorn app.main:app --reload --host 127.0.0.1 --port 8000"

echo Da mo cac cua so Terminal cho Auth (:8001), Catalog (:8002), Inventory (:8003), Order (:8004), Payment (:8005), Chatbot (:8007) va API Gateway (:8000).
exit /b
