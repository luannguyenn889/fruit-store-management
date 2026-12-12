@echo off
setlocal
REM ============================================================================
REM MODULE: run_backend.bat
REM NHIEM VU: Khoi dong cac tien trinh Backend SOA doc lap trong cac cua so Terminal:
REM           1. Auth Service      -> http://localhost:8001/docs (fruitstore_auth_db)
REM           2. Catalog Service   -> http://localhost:8002/docs (fruitstore_catalog_db)
REM           3. Inventory Service -> http://localhost:8003/docs (fruitstore_inventory_db)
REM           4. Order Service     -> http://localhost:8004/docs (fruitstore_order_db)
REM           5. Payment Service   -> http://localhost:8005/docs (fruitstore_payment_db)
REM           6. Reporting Service -> http://localhost:8006/docs (fruitstore_reporting_db)
REM           7. Chatbot Service   -> http://localhost:8007/docs (AI assistant)
REM           8. API Gateway       -> http://localhost:8000/docs (Cong proxy chinh)
REM ============================================================================

set "ROOT_DIR=%~dp0"
set "PY_EXE=%ROOT_DIR%backend\.venv\Scripts\python.exe"

if not exist "%PY_EXE%" (
    echo [LOI] Khong tim thay Python virtualenv tai: "%PY_EXE%"
    echo Vui long tao virtualenv va cai dat dependencies trong thu muc backend\.venv truoc.
    exit /b 1
)

echo ============================================================================
echo   KHOI DONG HE THONG BACKEND SOA FRUITSTORE (MICROSERVICES DOC LAP)
echo ============================================================================

call :start_service "FruitStore - Auth Service (:8001)"      0B "%ROOT_DIR%backend\services\auth-service"      8001
call :start_service "FruitStore - Catalog Service (:8002)"   0E "%ROOT_DIR%backend\services\catalog-service"   8002
call :start_service "FruitStore - Inventory Service (:8003)" 0D "%ROOT_DIR%backend\services\inventory-service" 8003
call :start_service "FruitStore - Order Service (:8004)"     0C "%ROOT_DIR%backend\services\order-service"     8004
call :start_service "FruitStore - Payment Service (:8005)"   09 "%ROOT_DIR%backend\services\payment-service"   8005
call :start_service "FruitStore - Reporting Service (:8006)" 03 "%ROOT_DIR%backend\services\reporting-service" 8006
call :start_service "FruitStore - Chatbot Service (:8007)"   0F "%ROOT_DIR%backend\services\chatbot-service"   8007
call :start_service "FruitStore - API Gateway (:8000)"       0A "%ROOT_DIR%backend\gateway"                    8000

echo Da mo cac cua so Terminal cho cac service Backend hien co.
exit /b 0

:start_service
set "SVC_TITLE=%~1"
set "SVC_COLOR=%~2"
set "SVC_DIR=%~3"
set "SVC_PORT=%~4"
if exist "%SVC_DIR%\app\main.py" goto :launch_service
echo [BO QUA] %SVC_TITLE% chua duoc khoi tao (thieu %SVC_DIR%\app\main.py).
exit /b 0

:launch_service
start "%SVC_TITLE%" /D "%SVC_DIR%" cmd /k "color %SVC_COLOR% & "%PY_EXE%" -m uvicorn app.main:app --reload --host 127.0.0.1 --port %SVC_PORT%"
exit /b 0
