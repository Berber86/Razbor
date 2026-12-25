#!/usr/bin/env bash
# Единая точка запуска: ставит зависимости, собирает фронтенд при необходимости
# и поднимает один uvicorn-процесс, который раздаёт и API, и интерфейс.
set -euo pipefail
cd "$(dirname "$0")"

PORT="${PORT:-8000}"
PYTHON_BIN="${PYTHON_BIN:-python3}"

if [ ! -d .venv ]; then
  echo "→ создаю venv"
  "$PYTHON_BIN" -m venv .venv
fi

echo "→ зависимости python"
.venv/bin/pip install --quiet --upgrade pip
.venv/bin/pip install --quiet -r requirements.txt

if [ ! -f backend/app/static/index.html ]; then
  echo "→ собираю фронтенд (первый запуск)"
  (cd web && npm install --no-audit --no-fund --silent && npm run build)
fi

if [ "${DEV:-0}" = "1" ]; then
  echo "→ dev режим: uvicorn --reload на 0.0.0.0:${PORT}, vite — отдельно (cd web && npm run dev)"
  exec .venv/bin/uvicorn backend.app.main:app --host 0.0.0.0 --port "${PORT}" --reload
fi

echo "→ http://localhost:${PORT}"
exec .venv/bin/uvicorn backend.app.main:app --host 0.0.0.0 --port "${PORT}"
