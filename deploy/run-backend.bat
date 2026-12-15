@echo off
REM Start the ORQEVA backend API from this VPS (reads the repo .env).
setlocal
cd /d "%~dp0.."

set PY=.venv\Scripts\python.exe
if not exist "%PY%" set PY=python

if not exist logs mkdir logs
%PY% -m uvicorn backend.main:app --host 0.0.0.0 --port 8001 >> logs\backend.out.log 2>> logs\backend.err.log
