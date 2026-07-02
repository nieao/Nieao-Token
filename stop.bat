@echo off
setlocal enabledelayedexpansion
title NieaoToken Stop

echo Stopping Nieao-Token (port 8265)...
for /f "tokens=5" %%a in ('netstat -ano 2^>nul ^| findstr ":8265 " ^| findstr "LISTENING"') do (
    echo   Killing PID %%a
    taskkill /F /PID %%a >nul 2>&1
)
echo Done.
pause
endlocal
