#!/usr/bin/env bash
set -e
cd "$(dirname "$0")"
if [ ! -d .venv ]; then
  echo "First run: setting up..."
  python3 -m venv .venv
fi
.venv/bin/pip install -q -r requirements.txt
[ -f .env ] || cp .env.example .env
echo "Jobhunt is running at http://localhost:8010  (Ctrl+C to stop)"
( sleep 2; (command -v open >/dev/null && open http://localhost:8010) || (command -v xdg-open >/dev/null && xdg-open http://localhost:8010) || true ) &
.venv/bin/python -m uvicorn app.main:app --port 8010
