"""Serverless-вход для Vercel: то же FastAPI-приложение под ASGI-адаптером Mangum.

Нужен только платформе — она ищет функции в каталоге `api/` и вызывает экспортированный
`handler`. Локально приложение запускается напрямую:

    .venv/bin/uvicorn backend.app.main:app --host 0.0.0.0 --port 8000
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from mangum import Mangum  # noqa: E402  — импорт после правки sys.path

from backend.app.main import app as fastapi_app  # noqa: E402

# lifespan="off": платформа не вызывает ASGI-startup, а store создаёт каталоги сессий лениво.
handler = Mangum(fastapi_app, lifespan="off")
