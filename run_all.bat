@echo off
setlocal
REM ============================================================================
REM MODULE: run_all.bat
REM NHIEM VU: Khoi dong dong loat toan bo he thong Backend SOA
REM           (Auth, Catalog, Inventory, Order, Payment, Reporting, Chatbot, API Gateway)
REM           va Angular Frontend (:4200) trong cac cua so Terminal rieng biet.
REM ============================================================================

echo Dang khoi dong toan bo he thong FruitStore SOA (Backend Services + Angular Frontend)...
call "%~dp0run_backend.bat"
if errorlevel 1 (
    echo [LOI] Khoi dong Backend that bai. Dung khoi dong Frontend.
    exit /b 1
)

timeout /t 2 /nobreak >nul 2>&1
call "%~dp0run_frontend.bat"
if errorlevel 1 (
    echo [LOI] Khoi dong Frontend that bai.
    exit /b 1
)

echo.
echo Da gui lenh khoi dong toan bo he thong FruitStore SOA:
echo - API Gateway:       http://localhost:8000/docs
echo - Auth Service:      http://localhost:8001/docs
echo - Catalog Service:   http://localhost:8002/docs
echo - Inventory Service: http://localhost:8003/docs
echo - Order Service:     http://localhost:8004/docs
if exist "%~dp0backend\services\payment-service\app\main.py" (
    echo - Payment Service:   http://localhost:8005/docs
) else (
    echo - Payment Service:   [CHUA KHOI TAO]
)
if exist "%~dp0backend\services\reporting-service\app\main.py" (
    echo - Reporting Service: http://localhost:8006/docs
) else (
    echo - Reporting Service: [CHUA KHOI TAO]
)
if exist "%~dp0backend\services\chatbot-service\app\main.py" (
    echo - Chatbot Service:   http://localhost:8007/docs
)
echo - Frontend UI:       http://localhost:4200
exit /b 0
