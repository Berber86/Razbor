"""Serverless-вход для Vercel.

Платформа считает файл в `api/` функцией только тогда, когда видит на верхнем уровне либо
класс `handler(...)`, либо ASGI-приложение `app`. FastAPI уже ASGI, поэтому отдаём его напрямую:
Mangum-обёртка здесь не нужна и только мешает автодетекту.

Локальный запуск не меняется: uvicorn backend.app.main:app.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.app.main import app as _fastapi_app  # noqa: E402  — импорт после правки sys.path

# Имя `app` на верхнем уровне — точка входа, по ней Vercel находит функцию.
app = _fastapi_app
