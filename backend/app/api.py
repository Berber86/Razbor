"""HTTP-слой Итерации 1: старт сессии, калибровка, инспекция."""

from __future__ import annotations

import logging
from contextlib import contextmanager

from fastapi import APIRouter, HTTPException, status

from . import config, store
from .schemas import (
    DOSSIER_BLOCK_IDS,
    DOSSIER_MANDATORY_BLOCK_IDS,
    AssetCreateRequest,
    CalibrateRequest,
    CalibrationAnswers,
    DossierGenerateRequest,
    DossierReactRequest,
    DossierResponse,
    MemoryConsolidateRequest,
    MemoryConsolidateResponse,
    NuanceCreateRequest,
    ParadoxInitRequest,
    ParadoxResponse,
    ParadoxSubmitRequest,
    ProbeRequest,
    ProbeResponse,
    ProfileItemPatch,
    ProfileItemResponse,
    ProfileStateRequest,
    ProfileView,
    RoutesGenerateRequest,
    RoutesResponse,
    RoutesSelectRequest,
    SessionFile,
    StartSessionRequest,
    StartSessionResponse,
    SwarmInitRequest,
    SwarmInitResponse,
    UserProfile,
    utc_now,
)
from .services import (
    context_assembler,
    context_gap_analyzer,
    dossier_flow,
    dossier_generator,
    dossier_plan,
    info_gain_selector,
    llm_client,
    memory_consolidator,
    memory_flow,
    paradox_flow,
    paradox_investigator,
    profile_engine,
    providers,
    strategy_flow,
    strategy_generator,
    swarm_flow,
    swarm_generator,
    weight_engine,
)

logger = logging.getLogger("razbor.api")
router = APIRouter(prefix="/api", tags=["session"])


def _profile_from_payload(payload) -> UserProfile:
    """Профиль из localStorage пользователя: сервер не читает и не пишет его на диск."""
    profile = store.profile_from_view(payload.profile)
    store.use_profile_mode(payload.profile.mode)
    return profile


@contextmanager
def _llm_errors():
    """Единая карта ошибок LLM-слоя для агентов Итерации 2."""
    try:
        yield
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
    except (
        swarm_generator.Agent2ContractError,
        info_gain_selector.Agent3ContractError,
        paradox_investigator.ParadoxContractError,
        dossier_generator.Agent4ContractError,
        memory_consolidator.Agent5ContractError,
        strategy_generator.StrategyContractError,
    ) as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail={"message": str(exc), "diagnostics": []},
        ) from exc
    except FileNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(exc)) from exc


def _session_or_snapshot(session_id: str, snapshot: SessionFile | None) -> SessionFile:
    """Состояние сессии приходит только от клиента. Сервер не хранит сессии."""
    if snapshot is None or snapshot.session_id != session_id or not store.SESSION_ID_RE.match(session_id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Сессия не найдена: {session_id}")
    store.use_profile_mode(snapshot.profile_mode)
    return snapshot


@router.get("/health")
def health() -> dict:
    return {
        "status": "ok",
        "llm_mode": "mock" if config.use_mock_llm() else "live",
        "model": config.llm_model_label(),
        "default_llm": providers.defaults(),
        "llm_timeout_seconds": config.llm_timeout_seconds(),
        "hypotheses_counts": list(config.HYPOTHESES_COUNTS),
        "default_hypotheses_count": config.DEFAULT_HYPOTHESES_COUNT,
        "probe_limits": {str(n): list(weight_engine.probe_limits(n)) for n in config.HYPOTHESES_COUNTS},
        "providers": [p["id"] for p in providers.catalog()],
        "storage": "client-localStorage",
        "prompt_file": str(config.AGENT1_PROMPT_FILE),
        "dossier_block_ids": list(DOSSIER_BLOCK_IDS),
        "dossier_mandatory_blocks": list(DOSSIER_MANDATORY_BLOCK_IDS),
        "dossier_slice_signal_threshold": dossier_plan.SLICE_SIGNAL_THRESHOLD,
        "memory_layers": list(memory_flow.PROFILE_LAYERS),
        "agent5_timeout_seconds": config.agent5_timeout_seconds(),
        "radar": {
            "model": "independent_log_odds",
            "normalized_sum": False,
            "initial_confidence_range": [weight_engine.INITIAL_CONFIDENCE_LOW, weight_engine.INITIAL_CONFIDENCE_HIGH],
            "elimination_threshold": weight_engine.ELIMINATION_THRESHOLD,
            "confirmed_threshold": weight_engine.CONFIRMED_THRESHOLD,
            "uncertain_range": [weight_engine.UNCERTAIN_LOW, weight_engine.UNCERTAIN_HIGH],
            "eliminated_share_to_stop": weight_engine.ELIMINATED_SHARE_TO_STOP,
            "verdict_multipliers": weight_engine.VERDICT_MULTIPLIERS,
            "max_mutations_per_session": weight_engine.MUTATIONS_PER_SESSION,
        },
        "stage": "04_memory",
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
            "Сначала ключ берётся из localStorage браузера и приходит вместе с запросом.",
            "Если в браузере ключ пустой, используется env-ключ сервера (Vercel).",
        ],
    }


@router.post("/session/start", response_model=StartSessionResponse)
def start_session(payload: StartSessionRequest) -> StartSessionResponse:
    profile = _profile_from_payload(payload)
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

    profile_mode = payload.profile.mode
    session = SessionFile(
        session_id=store.new_session_id(),
        raw_query=query,
        stage="awaiting_calibration",
        llm=run_info,
        initial_extraction=analyzed.initial_extraction,
        calibration_schema=analyzed.calibration_schema,
        profile_mode=profile_mode,
    )
    mode_note = "чистый профиль нового пользователя" if profile_mode == "fresh" else "демо-профиль"
    store.touch(session, "session_created", f"Сессия создана, профиль прочитан ({mode_note}).")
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
            "Профиль подставлен к подтверждению в группах: " + "; ".join(dropped_groups),
        )
    store.touch(
        session,
        "awaiting_calibration",
        f"Пользователю предложено {len(analyzed.calibration_schema.chip_groups)} групп твёрдых фактов; "
        "открытых вопросов нет — они переехали в воронку парадоксов.",
    )
    return StartSessionResponse(
        session_id=session.session_id,
        created_at=session.created_at,
        stage=session.stage,
        raw_query=session.raw_query,
        session=session,
        initial_extraction=session.initial_extraction,
        calibration_schema=session.calibration_schema,
        profile_summary=store.profile_summary(profile),
        profile_mode=profile_mode,
        llm=run_info,
    )


def _restore_from_snapshot(session_id: str, payload: CalibrateRequest) -> SessionFile:
    """Клиент присылает снимок сессии: сервер не хранит её на диске."""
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
        profile_mode=snapshot.profile_mode,
    )
    store.use_profile_mode(snapshot.profile_mode)
    return session


@router.post("/session/{session_id}/calibrate", response_model=SessionFile)
def calibrate_session(session_id: str, payload: CalibrateRequest) -> SessionFile:
    session = _restore_from_snapshot(session_id, payload)

    if not session.initial_extraction or not session.calibration_schema:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Сессия не содержит первичного разбора — её нельзя калибровать.",
        )

    store.use_profile_mode(session.profile_mode)
    profile = _profile_from_payload(payload)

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
    # новая калибровка обнуляет старую воронку: парадоксы строятся по свежей рамке
    session.paradox_funnel = None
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
    return session


@router.post("/session/{session_id}/paradox/init", response_model=ParadoxResponse, tags=["paradox"])
def paradox_init(session_id: str, payload: ParadoxInitRequest) -> ParadoxResponse:
    """Агент Paradox_Investigator строит Раунд 1: 3 парадокса × 5 механизмов."""
    session = _session_or_snapshot(session_id, payload.session_snapshot)
    profile = _profile_from_payload(payload)

    try:
        with _llm_errors():
            session, runs = paradox_flow.init_funnel(session, profile, payload.llm)
    except paradox_flow.ParadoxNotReady as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc

    funnel = session.paradox_funnel
    if funnel is None:  # страховка контракта
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Воронка не создалась.")
    current = funnel.rounds[-1] if funnel.rounds else None
    return ParadoxResponse(
        session_id=session.session_id,
        stage=session.stage,
        session=session,
        funnel=funnel,
        round=current if funnel.status in {"round_1", "round_2", "round_3"} else None,
        completed=funnel.status in {"completed", "skipped"},
        skipped=funnel.status == "skipped",
        llm=runs,
    )


@router.post("/session/{session_id}/paradox/submit", response_model=ParadoxResponse, tags=["paradox"])
def paradox_submit(session_id: str, payload: ParadoxSubmitRequest) -> ParadoxResponse:
    """Ответы на текущий раунд → следующий раунд (2×4, 1×3) или финальный синтез истин."""
    session = _session_or_snapshot(session_id, payload.session_snapshot)
    profile = _profile_from_payload(payload)

    try:
        with _llm_errors():
            session, runs = paradox_flow.submit_round(
                session,
                profile,
                payload.answers,
                payload.skip_remaining,
                payload.llm,
            )
    except paradox_flow.ParadoxRoundRejected as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={"message": str(exc), "errors": exc.details},
        ) from exc
    except (paradox_flow.ParadoxNotReady, paradox_flow.ParadoxAlreadyFinished) as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc

    funnel = session.paradox_funnel
    if funnel is None:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Воронка потерялась.")
    current = funnel.rounds[-1] if funnel.rounds else None
    return ParadoxResponse(
        session_id=session.session_id,
        stage=session.stage,
        session=session,
        funnel=funnel,
        round=current if funnel.status in {"round_1", "round_2", "round_3"} else None,
        completed=funnel.status in {"completed", "skipped"},
        skipped=funnel.status == "skipped",
        llm=runs,
    )


@router.post("/session/{session_id}/swarm/init", response_model=SwarmInitResponse, tags=["swarm"])
def swarm_init(session_id: str, payload: SwarmInitRequest) -> SwarmInitResponse:
    """Агент 2 собирает рой N гипотез, Агент 3 сразу отдаёт зонд №1."""
    session = _session_or_snapshot(session_id, payload.session_snapshot)
    profile = _profile_from_payload(payload)
    funnel = session.paradox_funnel
    if funnel is not None and funnel.status in {"round_1", "round_2", "round_3"}:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"Воронка парадоксов не завершена (раунд {funnel.current_round}). "
                "Ответь на текущий раунд или нажми «Хватит, сразу к разбору»."
            ),
        )
    count = int(payload.hypotheses_count or session.hypotheses_count or config.DEFAULT_HYPOTHESES_COUNT)

    try:
        with _llm_errors():
            session, runs = swarm_flow.init_swarm(session, profile, count, payload.llm)
    except swarm_flow.SwarmNotReady as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc

    min_probes, max_probes = weight_engine.probe_limits(count)
    if session.current_probe is None:  # страховка контракта: init всегда отдаёт зонд
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Рой собран, но зонд не сгенерирован."
        )
    return SwarmInitResponse(
        session_id=session.session_id,
        stage=session.stage,
        session=session,
        hypotheses_count=count,  # type: ignore[arg-type]
        hypotheses_swarm=session.hypotheses_swarm,
        probe=session.current_probe,
        probes_used=len(session.probes_history),
        max_probes=max_probes,
        min_probes=min_probes,
        llm=runs,
    )


@router.post("/session/{session_id}/probe", response_model=ProbeResponse, tags=["swarm"])
def answer_probe(session_id: str, payload: ProbeRequest) -> ProbeResponse:
    """Ответ на текущий зонд: вердикты Агента 3 → детерминированные веса → следующий зонд или итог."""
    session = _session_or_snapshot(session_id, payload.session_snapshot)
    from .schemas import ProbeAnswer  # локально: не раздувать шапку импортов

    profile = _profile_from_payload(payload)
    answer = ProbeAnswer(
        option_ids=payload.option_ids,
        free_text=payload.free_text,
        nothing_fits=payload.nothing_fits,
    )
    if payload.nothing_fits:
        answer.option_ids = []

    try:
        with _llm_errors():
            session, step, stop_reason, runs = swarm_flow.apply_probe_answer(session, profile, answer, payload.llm)
    except swarm_flow.SwarmNotReady as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except (swarm_flow.SwarmAlreadyFinished, swarm_flow.ProbeNotFound) as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except swarm_flow.ProbeAnswerRejected as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={"message": str(exc), "errors": exc.details},
        ) from exc

    count = int(session.hypotheses_count or len(session.hypotheses_swarm) or config.DEFAULT_HYPOTHESES_COUNT)
    min_probes, max_probes = weight_engine.probe_limits(count)
    _ = stop_reason  # причина уже внутри diagnosis_summary и в событиях сессии
    return ProbeResponse(
        session_id=session.session_id,
        stage=session.stage,
        session=session,
        hypotheses_count=count,  # type: ignore[arg-type]
        hypotheses_swarm=session.hypotheses_swarm,
        applied=step,
        next_probe=session.current_probe,
        diagnosis_summary=session.diagnosis_summary,
        probes_used=len(session.probes_history),
        max_probes=max_probes,
        min_probes=min_probes,
        llm=runs,
    )


@router.post("/session/{session_id}/routes/generate", response_model=RoutesResponse, tags=["routes"])
def routes_generate(session_id: str, payload: RoutesGenerateRequest) -> RoutesResponse:
    """Strategy_Architect строит 2–3 ортогональных маршрута после остановки воронки."""
    session = _session_or_snapshot(session_id, payload.session_snapshot)
    profile = _profile_from_payload(payload)

    try:
        with _llm_errors():
            session, runs, cached = strategy_flow.generate_routes(session, profile, payload.llm)
    except strategy_flow.RoutesNotReady as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc

    if session.strategy_space is None:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Маршруты не собрались: пустой результат Strategy_Architect.",
        )
    return RoutesResponse(
        session_id=session.session_id,
        stage=session.stage,
        session=session,
        strategy_space=session.strategy_space,
        cached=cached,
        llm=runs,
    )


@router.post("/session/{session_id}/routes/select", response_model=RoutesResponse, tags=["routes"])
def routes_select(session_id: str, payload: RoutesSelectRequest) -> RoutesResponse:
    """Фиксирует выбранный маршрут: без него досье не строится."""
    session = _session_or_snapshot(session_id, payload.session_snapshot)
    try:
        session = strategy_flow.select_route(session, payload.route_id, payload.user_note)
    except strategy_flow.RoutesNotReady as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except strategy_flow.RouteNotFound as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    if session.strategy_space is None:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Пространство решений исчезло из сессии."
        )
    return RoutesResponse(
        session_id=session.session_id,
        stage=session.stage,
        session=session,
        strategy_space=session.strategy_space,
        cached=False,
        llm=[],
    )


@router.post("/session/{session_id}/dossier/generate", response_model=DossierResponse, tags=["dossier"])
def dossier_generate(session_id: str, payload: DossierGenerateRequest) -> DossierResponse:
    """Агент 4 собирает стратегическое досье из контекста, роя и истории зондов."""
    session = _session_or_snapshot(session_id, payload.session_snapshot)
    profile = _profile_from_payload(payload)

    try:
        with _llm_errors():
            session, runs, cached = dossier_flow.generate_dossier(session, profile, payload.llm)
    except dossier_flow.DossierNotReady as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc

    if session.dossier is None:  # страховка контракта: успешный синтез всегда даёт досье
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Досье не собралось: пустой результат Агента 4."
        )
    return DossierResponse(
        session_id=session.session_id,
        stage=session.stage,
        session=session,
        dossier=session.dossier,
        llm=runs,
        cached=cached,
    )


@router.post(
    "/session/{session_id}/dossier/block/{block_id}/react",
    response_model=DossierResponse,
    tags=["dossier"],
)
def dossier_react(session_id: str, block_id: str, payload: DossierReactRequest) -> DossierResponse:
    """Подтверждение, углубление или оспаривание блока. Каждая реакция остаётся в файле сессии."""
    session = _session_or_snapshot(session_id, payload.session_snapshot)
    profile = _profile_from_payload(payload)

    try:
        with _llm_errors():
            session, block, interaction, runs = dossier_flow.react_to_block(
                session,
                profile,
                block_id,
                payload.action,
                payload.user_note,
                payload.llm,
            )
    except (dossier_flow.DossierNotReady, dossier_flow.DossierMissing) as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except dossier_flow.DossierBlockNotFound as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except dossier_flow.DossierActionRejected as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={"message": str(exc), "errors": exc.details},
        ) from exc

    if session.dossier is None:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Досье пропало из сессии.")
    return DossierResponse(
        session_id=session.session_id,
        stage=session.stage,
        session=session,
        dossier=session.dossier,
        block=block,
        interaction=interaction,
        llm=runs,
    )


@router.post("/profile/nuances", response_model=ProfileItemResponse, tags=["memory"])
def create_profile_nuance(payload: NuanceCreateRequest) -> ProfileItemResponse:
    """Ручное добавление жизненного нюанса: сразу verified_by_user, TTL по категории или вручную."""
    profile = _profile_from_payload(payload)
    view, nuance = memory_flow.create_nuance(profile, payload)
    return ProfileItemResponse(
        profile=view,
        item_id=nuance.id,
        layer="life_nuances",
        message=f"Факт {nuance.id} добавлен, актуален до {nuance.expires_at.date().isoformat()}",
    )


@router.post("/profile/assets", response_model=ProfileItemResponse, tags=["memory"])
def create_profile_asset(payload: AssetCreateRequest) -> ProfileItemResponse:
    """Ручное добавление актива: источник user_edited, доступно в «Памяти»."""
    profile = _profile_from_payload(payload)
    view, asset = memory_flow.create_asset(profile, payload)
    return ProfileItemResponse(
        profile=view,
        item_id=asset.id,
        layer="assets_and_superpowers",
        message=f"Актив {asset.id} добавлен: {asset.category}",
    )


@router.patch(
    "/profile/assets_and_superpowers/{item_id}",
    response_model=ProfileItemResponse,
    tags=["memory"],
)
def patch_profile_asset(item_id: str, payload: ProfileItemPatch) -> ProfileItemResponse:
    """Явный маршрут правки актива: тот же универсальный PATCH, но стабильный путь для UI."""
    return patch_profile_item("assets_and_superpowers", item_id, payload)


@router.delete(
    "/profile/assets_and_superpowers/{item_id}",
    response_model=ProfileItemResponse,
    tags=["memory"],
)
def delete_profile_asset(item_id: str, payload: ProfileStateRequest) -> ProfileItemResponse:
    """Удаление актива с tombstone: повторная консолидация его не воскресит."""
    return delete_profile_item("assets_and_superpowers", item_id, payload)


@router.patch("/profile/{layer}/{item_id}", response_model=ProfileItemResponse, tags=["memory"])
def patch_profile_item(layer: str, item_id: str, payload: ProfileItemPatch) -> ProfileItemResponse:
    """Ручное редактирование записи: текст, вес, уверенность, статус, продление TTL."""
    profile = _profile_from_payload(payload)
    try:
        view, changed_id = memory_flow.patch_item(profile, layer, item_id, payload)
    except memory_flow.ProfileItemNotFound as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except profile_engine.ProfileEditRejected as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={"message": str(exc), "errors": []},
        ) from exc
    return ProfileItemResponse(profile=view, item_id=changed_id, layer=layer, message="Изменения сохранены")


@router.delete("/profile/{layer}/{item_id}", response_model=ProfileItemResponse, tags=["memory"])
def delete_profile_item(layer: str, item_id: str, payload: ProfileStateRequest) -> ProfileItemResponse:
    """Удаление записи любого слоя. Оставляем след, чтобы повторная консолидация её не воскресила."""
    profile = _profile_from_payload(payload)
    try:
        view = memory_flow.delete_item(profile, layer, item_id)
    except memory_flow.ProfileItemNotFound as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return ProfileItemResponse(profile=view, item_id=item_id, layer=layer, message="Запись удалена")


@router.post(
    "/session/{session_id}/memory/consolidate",
    response_model=MemoryConsolidateResponse,
    tags=["memory"],
)
def consolidate_memory(session_id: str, payload: MemoryConsolidateRequest) -> MemoryConsolidateResponse:
    """Агент 5: патч памяти по завершённой сессии. Повтор без новых реакций отдаётся из кэша."""
    session = _session_or_snapshot(session_id, payload.session_snapshot)
    profile = _profile_from_payload(payload)

    try:
        with _llm_errors():
            session, profile, consolidation, runs, _cached = memory_flow.consolidate(
                session, profile, force=payload.force, settings=payload.llm
            )
    except memory_flow.MemoryNotReady as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc

    return MemoryConsolidateResponse(
        session_id=session.session_id,
        stage=session.stage,
        session=session,
        consolidation=consolidation,
        profile=ProfileView.from_profile(profile, mode=payload.profile.mode),
        llm=runs,
    )
