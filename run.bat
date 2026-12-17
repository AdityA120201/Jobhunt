@echo off
cd /d "%~dp0"
if not exist .venv (
  echo First run: setting up...
  python -m venv .venv
)
.venv\Scripts\pip install -q -r requirements.txt
if not exist .env copy .env.example .env >nul
echo Jobhunt is running at http://localhost:8010  (close this window to stop)
start "" http://localhost:8010
.venv\Scripts\python -m uvicorn app.main:app --port 8010
