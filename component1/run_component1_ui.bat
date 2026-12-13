@echo off
chcp 65001 >nul
setlocal EnableDelayedExpansion

set COMP1=%~dp0
echo ============================================================
echo   Component 1: Log Ingestion ^& Memory Failure Pipeline UI
echo   Root: %COMP1%
echo ============================================================
echo.

set VENV=%COMP1%venv311
if not exist "%VENV%\Scripts\python.exe" set "VENV=%COMP1%venv"

if not exist "%VENV%\Scripts\python.exe" (
    echo [INFO] Creating Python virtual environment for Component 1...
    python -m venv "%COMP1%venv311"
    if errorlevel 1 goto :failed
    set "VENV=%COMP1%venv311"
)

echo [INFO] Checking Component 1 Python dependencies...
"%VENV%\Scripts\python.exe" -m pip show fastapi uvicorn numpy pandas scikit-learn requests drain3 >nul 2>&1
if errorlevel 1 (
    echo [INFO] Installing Component 1 requirements...
    "%VENV%\Scripts\python.exe" -m pip install -r "%COMP1%requirements.txt"
    if errorlevel 1 goto :failed
)

echo [INFO] Starting Component 1 backend and Process Explorer UI on port 8001...
start "COMP1 - Process Explorer :8001" /D "%COMP1%" "%VENV%\Scripts\python.exe" -m uvicorn app:app --host 0.0.0.0 --port 8001 --reload
if errorlevel 1 goto :failed

echo [INFO] Waiting for Component 1 API to become ready...
set /a ATTEMPTS=0
:wait_for_api
curl.exe --silent --fail http://127.0.0.1:8001/api/status >nul
if not errorlevel 1 goto :api_ready
set /a ATTEMPTS+=1
if %ATTEMPTS% geq 180 goto :startup_timeout
timeout /t 2 /nobreak >nul
goto :wait_for_api

:api_ready
echo [INFO] Opening Component 1 UI in default browser...
start "" "http://localhost:8001/"

echo.
echo ============================================================
echo   Component 1 Process Explorer is live at:
echo   http://localhost:8001/
echo ============================================================
echo.
exit /b 0

:failed
echo.
echo [ERROR] Component 1 could not start. Check the error above.
pause
exit /b 1

:startup_timeout
echo.
echo [ERROR] Component 1 API did not become ready within 6 minutes.
pause
exit /b 1
