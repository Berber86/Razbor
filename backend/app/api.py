"""HTTP-слой Итерации 1: старт сессии, калибровка, инспекция."""

from __future__ import annotations

import logging

from fastapi import APIRouter, HTTPException, status

from . import config, store
from .schemas import (
    CalibrateRequest,
    CalibrationAnswers,
    SessionFile,
    StartSessionRequest,
    StartSessionResponse,
    utc_now,
)
from .services import context_assembler, context_gap_analyzer, llm_client, providers

logger = logging.getLogger("razbor.api")
router = APIRouter(prefix="/api", tags=["session"])


def _load_profile_or_500():
    try:
        return store.load_profile()
    except store.ProfileNotFound as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Профиль пользователя не найден: {config.PROFILE_PATH}",
        ) from exc
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Профиль повреждён и не читается: {exc}",
        ) from exc


@router.get("/health")
def health() -> dict:
    profile_ok = config.PROFILE_PATH.exists()
    try:
        profile = store.load_profile() if profile_ok else None
    except Exception:  # noqa: BLE001
        profile = None
    return {
        "status": "ok",
        "llm_mode": "mock" if config.use_mock_llm() else "live",
        "model": config.llm_model_label(),
        "default_llm": providers.defaults(),
        "llm_timeout_seconds": config.llm_timeout_seconds(),
        "providers": [p["id"] for p in providers.catalog()],
        "profile_loaded": profile is not None,
        "profile_user_id": profile.user_id if profile else None,
        "sessions_dir": str(config.SESSIONS_DIR),
        "prompt_file": str(config.AGENT1_PROMPT_FILE),
        "stage": "01_context_collection",
    }


@router.get("/llm/providers")
def llm_providers() -> dict:
    """Каталог провайдеров для окна настроек: без значений ключей, только флаги наличия в env."""
    return {
        "providers": providers.catalog(),
        "defaults": providers.defaults(),
        "mock_mode": config.use_mock_llm(),
        "model_pattern": providers.MODEL_RE.pattern,
        "notes": [
            "Ключ хранится только в localStorage браузера и приходит вместе с запросом.",
            "Серверный env-ключ используется, если в браузере ключ пустой.",
        ],
    }


@router.post("/session/start", response_model=StartSessionResponse)
def start_session(payload: StartSessionRequest) -> StartSessionResponse:
    profile = _load_profile_or_500()
    query = payload.query.strip()

    try:
        analyzed, run_info, dropped_groups = context_gap_analyzer.analyze(query, profile, payload.llm)
    except providers.MissingApiKey as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"message": str(exc), "diagnostics": exc.diagnostics},
        ) from exc
    except providers.ProviderConfigError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={"message": str(exc), "diagnostics": getattr(exc, "diagnostics", [])},
        ) from exc
    except llm_client.LLMProviderError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail={"message": str(exc), "diagnostics": exc.diagnostics},
        ) from exc
    except llm_client.LLMContractError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail={"message": f"Модель вернула невалидный ответ: {exc}", "diagnostics": []},
        ) from exc
    except context_gap_analyzer.AgentContractError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail={"message": str(exc), "diagnostics": []},
        ) from exc
    except FileNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(exc)) from exc

    session = SessionFile(
        session_id=store.new_session_id(),
        raw_query=query,
        stage="awaiting_calibration",
        llm=run_info,
        initial_extraction=analyzed.initial_extraction,
        calibration_schema=analyzed.calibration_schema,
    )
    store.touch(session, "session_created", "Сессия создана, профиль прочитан (read-only).")
    provider_note = f"{run_info.provider} / " if run_info.provider else ""
    format_note = f", формат {run_info.response_format}" if run_info.response_format else ""
    store.touch(
        session,
        "agent1_analysis",
        f"Агент 1 вызван в режиме {run_info.mode} ({provider_note}{run_info.model}){format_note}, "
        f"{run_info.latency_ms} мс, попыток: {run_info.attempts}.",
    )
    if dropped_groups:
        store.touch(
            session,
            "profile_guard",
            "Убраны группы, дублирующие актуальный профиль: " + "; ".join(dropped_groups),
        )
    store.touch(
        session,
        "awaiting_calibration",
        f"Пользователю предложено {len(analyzed.calibration_schema.chip_groups)} групп параметров и "
        f"{len(analyzed.calibration_schema.optional_questions)} опциональных вопроса.",
    )
    store.save_session(session)

    return StartSessionResponse(
        session_id=session.session_id,
        created_at=session.created_at,
        stage=session.stage,
        raw_query=session.raw_query,
        initial_extraction=session.initial_extraction,
        calibration_schema=session.calibration_schema,
        profile_summary=store.profile_summary(profile),
        llm=run_info,
    )


def _restore_from_snapshot(session_id: str, payload: CalibrateRequest) -> SessionFile:
    """Serverless-фолбэк: файла сессии нет (другой инстанс, /tmp пуст), но клиент прислал снимок."""
    if payload.session_snapshot is None or not store.SESSION_ID_RE.match(session_id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Сессия не найдена: {session_id}")
    snapshot = payload.session_snapshot
    session = SessionFile(
        session_id=session_id,
        raw_query=snapshot.raw_query,
        stage="awaiting_calibration",
        llm=snapshot.llm,
        initial_extraction=snapshot.initial_extraction,
        calibration_schema=snapshot.calibration_schema,
    )
    logger.warning("session %s restored from client snapshot (no session file on this instance)", session_id)
    store.touch(
        session,
        "session_restored",
        "Файл сессии недоступен на этом инстансе — состояние восстановлено из снимка клиента.",
    )
    return session


@router.post("/session/{session_id}/calibrate", response_model=SessionFile)
def calibrate_session(session_id: str, payload: CalibrateRequest) -> SessionFile:
    try:
        session = store.load_session(session_id)
    except store.SessionNotFound:
        session = _restore_from_snapshot(session_id, payload)
    except store.SessionCorrupted as exc:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(exc)) from exc

    if not session.initial_extraction or not session.calibration_schema:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Сессия не содержит первичного разбора — её нельзя калибровать.",
        )

    profile = _load_profile_or_500()

    answers = CalibrationAnswers(
        selected_chips={} if payload.skipped else payload.selected_chips,
        optional_answers={} if payload.skipped else payload.optional_answers,
        skipped=payload.skipped,
    )

    try:
        final_payload = context_assembler.assemble(
            raw_query=session.raw_query,
            extraction=session.initial_extraction,
            schema=session.calibration_schema,
            answers=answers,
            profile=profile,
        )
    except context_assembler.CalibrationValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={"message": str(exc), "errors": exc.details},
        ) from exc

    session.calibration_answers = answers
    session.final_context_payload = final_payload
    session.stage = "context_collected"
    session.updated_at = utc_now()

    if answers.skipped:
        store.touch(session, "calibration_skipped", "Пользователь пропустил калибровку целиком.")
    else:
        chosen = sum(len(v) for v in answers.selected_chips.values())
        store.touch(
            session,
            "calibration_submitted",
            f"Выбрано чипсов: {chosen}; открытых ответов: {len(answers.optional_answers)}.",
        )
    store.touch(
        session,
        "context_assembled",
        f"Собран final_context_payload. Полнота контекста: {final_payload.completeness.score}% "
        f"({final_payload.completeness.level}).",
    )
    store.save_session(session)
    return session


@router.get("/session/{session_id}", response_model=SessionFile)
def get_session(session_id: str) -> SessionFile:
    try:
        return store.load_session(session_id)
    except store.SessionNotFound as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Сессия не найдена: {session_id}") from exc


@router.get("/sessions")
def list_sessions(limit: int = 20) -> dict:
    return {"items": store.list_sessions(limit=max(1, min(limit, 100)))}


@router.get("/profile")
def get_profile() -> dict:
    profile = _load_profile_or_500()
    return profile.model_dump(mode="json")
