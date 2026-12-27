"""Точка входа FastAPI.

Один процесс обслуживает и API, и собранный фронтенд:
    .venv/bin/uvicorn backend.app.main:app --host 0.0.0.0 --port 8000
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from . import config, store
from .api import router as api_router
from .services import llm_client

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logger = logging.getLogger("razbor")

@asynccontextmanager
async def lifespan(_: FastAPI):
    config.ensure_dirs()
    logger.info(
        "RAZBOR stage 04 | LLM mode=%s | profile_state=%s | sessions=%s",
        "mock" if config.use_mock_llm() else "live",
        config.profile_state_path(),
        config.SESSIONS_DIR,
    )
    yield


app = FastAPI(
    title="RAZBOR · Stage 01 — Context Collection",
    version="1.0.0",
    description="Приём запроса, первичный разбор Агентом 1 и блиц-калибровка контекста.",
    lifespan=lifespan,
)

@app.middleware("http")
async def llm_timeout_budget_middleware(request, call_next):
    """Один общий бюджет ожидания LLM на HTTP-запрос: по умолчанию 170 секунд.

    Внутри запроса агенты могут ходить в LLM несколько раз; каждый следующий вызов
    получает только остаток бюджета, поэтому функция Vercel (maxDuration 180 с)
    успевает вернуть понятную ошибку вместо 504.
    """
    if not request.url.path.startswith("/api"):
        return await call_next(request)
    token = llm_client.start_llm_timeout_budget(config.llm_timeout_seconds())
    try:
        return await call_next(request)
    finally:
        llm_client.reset_llm_timeout_budget(token)


@app.middleware("http")
async def profile_mode_middleware(request, call_next):
    """Режим памяти приходит заголовком X-Razbor-Profile-Mode и живёт в контексте запроса.

    Продуктовый дефолт — fresh (личный профиль пользователя); demo оставлен только для
    внутренних тестов и обратной совместимости API.
    """
    token = store.use_profile_mode(request.headers.get("x-razbor-profile-mode"))
    try:
        return await call_next(request)
    finally:
        store.reset_profile_mode(token)


app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],  # локальная разработка: vite dev server + preview-домены
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(api_router)


# ─────────────────────────── собранный фронтенд ──────────────────────────────

if config.STATIC_DIR.exists() and (config.STATIC_DIR / "index.html").exists():
    assets_dir = config.STATIC_DIR / "assets"
    if assets_dir.exists():
        app.mount("/assets", StaticFiles(directory=assets_dir), name="assets")

    @app.get("/{full_path:path}", include_in_schema=False)
    def spa(full_path: str):
        # фронтенд не должен подменять 404 у API: опечатка в маршруте обязана быть видна
        if full_path.startswith(("api/", "api")):
            raise HTTPException(status_code=404, detail="Unknown API route")
        candidate = (config.STATIC_DIR / full_path).resolve()
        if full_path and candidate.is_file() and str(candidate).startswith(str(config.STATIC_DIR.resolve())):
            return FileResponse(candidate)
        return FileResponse(config.STATIC_DIR / "index.html")

else:

    @app.get("/", include_in_schema=False)
    def no_frontend() -> JSONResponse:
        return JSONResponse(
            {
                "service": "razbor-stage-01",
                "api": "/api/health, /api/session/start, /api/session/{id}/calibrate, /docs",
                "hint": "Фронтенд не собран. Выполни: cd web && npm install && npm run build",
            }
        )
