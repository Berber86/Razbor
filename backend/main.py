"""
FastAPI приложение — Итерация 1: приём запроса, первичный разбор (Агент 1)
и блиц-калибровка контекста. Конечный результат сессии — сохранённый
SessionContextPayload, отображаемый на фронтенде.

Эндпоинты:
  POST /api/session/start              — принять запрос, запустить Агента 1.
  POST /api/session/{id}/calibrate     — упаковать итоговый контекст.
  GET  /api/session/{id}               — забрать сохранённую сессию (для перезагрузки).
  GET  /                              — отдать собранный фронтенд (frontend/dist).
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any, Dict

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

import storage
from agent1 import analyze, build_final_payload
from llm_client import USE_MOCK_LLM
from schemas import (
    CalibrateRequest,
    CalibrationSchema,
    FinalContextPayload,
    InitialExtraction,
    StartRequest,
)

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("razbor.api")

app = FastAPI(title="Razbor — Agent 1 (Context_Gap_Analyzer)", version="0.1.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/api/health")
def health() -> Dict[str, Any]:
    return {"status": "ok", "use_mock_llm": USE_MOCK_LLM}


@app.post("/api/session/start")
def session_start(body: StartRequest) -> Dict[str, Any]:
    profile = storage.read_profile()
    analysis = analyze(body.query, profile)

    session = storage.create_session(
        raw_query=body.query,
        initial_extraction=analysis.initial_extraction.model_dump(mode="json"),
        calibration_schema=analysis.calibration_schema.model_dump(mode="json"),
    )
    logger.info("session %s started (mock=%s)", session["session_id"], USE_MOCK_LLM)

    return {
        "session_id": session["session_id"],
        "initial_extraction": session["initial_extraction"],
        "calibration_schema": session["calibration_schema"],
    }


@app.post("/api/session/{session_id}/calibrate")
def session_calibrate(session_id: str, body: CalibrateRequest) -> FinalContextPayload:
    session = storage.get_session(session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="Сессия не найдена")

    extraction = session["initial_extraction"]
    calibration_schema = session["calibration_schema"]
    profile = storage.read_profile()

    # объединяем и валидируем
    payload = build_final_payload(
        session_id=session_id,
        created_at=session["created_at"],
        raw_query=session["raw_query"],
        extraction=InitialExtraction.model_validate(extraction),
        calibration_schema=CalibrationSchema.model_validate(calibration_schema),
        profile=profile,
        selected_chips=body.selected_chips,
        optional_answers=body.optional_answers,
        skipped=body.skipped,
    )

    session["calibration_answers"] = {
        "selected_chips": body.selected_chips,
        "optional_answers": body.optional_answers,
        "skipped": body.skipped,
    }
    session["final_context_payload"] = payload.model_dump(mode="json")
    storage.save_session(session)
    logger.info("session %s calibrated (skipped=%s)", session_id, body.skipped)

    return payload


@app.get("/api/session/{session_id}")
def session_get(session_id: str) -> Dict[str, Any]:
    session = storage.get_session(session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="Сессия не найдена")
    return session


# --------------------------------------------------------------------------- #
# Отдача собранного фронтенда (frontend/dist). При отсутствии — заглушка.
# --------------------------------------------------------------------------- #
_FRONTEND_DIST = Path(os.getenv("FRONTEND_DIST", str(Path(__file__).resolve().parent.parent / "frontend" / "dist")))


@app.get("/")
def index():
    index_file = _FRONTEND_DIST / "index.html"
    if index_file.exists():
        return FileResponse(index_file)
    return JSONResponse(
        {
            "message": "Razbor API работает. Фронтенд не собран — выполните сборку frontend (npm run build).",
            "docs": "/docs",
        }
    )


if _FRONTEND_DIST.exists():
    app.mount("/", StaticFiles(directory=str(_FRONTEND_DIST), html=True), name="static")
else:
    logger.warning("frontend/dist не найден по пути %s — отдаётся только API.", _FRONTEND_DIST)
