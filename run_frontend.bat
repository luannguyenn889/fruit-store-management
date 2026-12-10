@echo off
if /i "%~1" neq "spawned" (
    start "Fresh Orchard Frontend (Angular)" cmd /k ""%~f0" spawned"
    exit /b 0
)

title Fresh Orchard Frontend (Angular)
color 0B
echo ====================================================
echo   Khoi dong Fresh Orchard Frontend (Angular)
echo   Trang chu: http://localhost:4200
echo ====================================================
cd /d "%~dp0frontend"
npm start
pause
