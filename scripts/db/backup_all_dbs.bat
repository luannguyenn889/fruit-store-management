@echo off
setlocal
REM ============================================================================
REM MODULE: scripts/db/backup_all_dbs.bat
REM NHIEM VU: Wrapper chay script PowerShell sao luu 6 DB PostgreSQL FruitStore (FR-H04).
REM ============================================================================

powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0backup_all_dbs.ps1" %*
exit /b %ERRORLEVEL%
