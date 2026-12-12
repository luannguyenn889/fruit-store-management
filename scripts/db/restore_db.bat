@echo off
setlocal
REM ============================================================================
REM MODULE: scripts/db/restore_db.bat
REM NHIEM VU: Wrapper chay script PowerShell phuc hoi doc lap DB PostgreSQL (FR-H04).
REM ============================================================================

powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0restore_db.ps1" %*
exit /b %ERRORLEVEL%
