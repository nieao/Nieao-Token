@echo off
:: ========== Anti-Crash Guard Shell ==========
if /i not "%~1"=="--guarded" (
    start "NieaoToken Launcher" cmd /k ""%~f0" --guarded"
    exit /b 0
)
:: ========== End Guard ==========

setlocal enabledelayedexpansion
title NieaoToken

echo.
echo   ========================================
echo     Nieao-Token - Usage Dashboard
echo   ========================================
echo.

set "SCRIPT_DIR=%~dp0"

:: 1. Clean port 8265
echo [1/3] Checking port 8265...
for /f "tokens=5" %%a in ('netstat -ano 2^>nul ^| findstr ":8265 " ^| findstr "LISTENING"') do (
    echo   Port in use ^(PID: %%a^), killing...
    taskkill /F /PID %%a >nul 2>&1
)
echo   Port ready
echo.

:: 2. Start backend
echo [2/3] Starting server...
cd /d "%SCRIPT_DIR%backend"
if errorlevel 1 (
    echo   ERROR: cannot cd into backend folder
    goto :hold
)
if not exist "app.py" (
    echo   ERROR: backend/app.py not found
    goto :hold
)
start "NieaoToken-8265" cmd /k "set PYTHONUTF8=1 && python app.py"
timeout /t 3 /nobreak >nul
echo.

:: 3. Open browser
echo [3/3] Opening browser...
timeout /t 2 /nobreak >nul
start "" "http://localhost:8265"
echo.
echo   ========================================
echo     Dashboard: http://localhost:8265
echo   ========================================

:hold
echo.
echo Press any key to close this launcher window...
pause >nul
endlocal
