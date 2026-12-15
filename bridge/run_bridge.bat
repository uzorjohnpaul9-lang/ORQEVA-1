@echo off
REM Start the ORQEVA MT5 bridge on this Windows VPS next to the Exness terminal.
REM Reads MT5_BRIDGE_TOKEN / MT5_TERMINAL_PATH / MT5_DEFAULT_SERVER from the repo .env.
setlocal
cd /d "%~dp0.."

set PY=.venv\Scripts\python.exe
if not exist "%PY%" set PY=python

%PY% -m uvicorn bridge.mt5_bridge:app --host 127.0.0.1 --port 8100
