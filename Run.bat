@echo off
title SentinelCode
cd /d "%~dp0"
python -c "import uvicorn, fastapi" 2>nul
if errorlevel 1 (
    echo Installing dependencies...
    python -m pip install -r requirements.txt
)
start "" cmd /c "timeout /t 2 /nobreak >nul && start http://127.0.0.1:8001"
python -m uvicorn server:app --host 127.0.0.1 --port 8001
pause
