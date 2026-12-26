"""Этап 05 «маршруты»: пространство решений между итогом роя и досье.

Маршруты не генерируются автоматически до диагностики: им нужен подтверждённый итог,
а досье не строится, пока человек не выбрал маршрут. Это единственный источник правды
для перехода ``diagnosed → routes_ready → routes_selected → dossier_ready``.
"""

from __future__ import annotations

from .. import store
from ..schemas import (
    LLMRunInfo,
    LLMSettings,
    SessionFile,
    UserProfile,
    utc_now,
)
from . import strategy_generator


class RoutesNotReady(RuntimeError):
    """Воронка ещё не остановлена: пространство решений не из чего строить."""


class RouteNotFound(ValueError):
    """Выбранного маршрута нет в текущем пространстве решений."""


def _context(session: SessionFile):
    if session.final_context_payload is None:
        raise RoutesNotReady("Контекст не собран: сначала пройди калибровку и воронку.")
    return session.final_context_payload


def generate_routes(
    session: SessionFile,
    profile: UserProfile,
    settings: LLMSettings | None = None,
) -> tuple[SessionFile, list[LLMRunInfo], bool]:
    """Строит 2–3 маршрута один раз. Возвращает (сессия, вызовы LLM, признак кэша)."""
    context = _context(session)
    if session.diagnosis_summary is None:
        raise RoutesNotReady(
            "Маршруты строятся после остановки воронки: сначала заверши диагностику, затем вызови /routes/generate."
        )
    space = session.strategy_space
    if space is not None and space.routes:
        # выбор уже сделан — повторная генерация не должна затирать решение человека
        return session, [], True

    new_space, run_info, note = strategy_generator.generate(
        context,
        profile,
        session.hypotheses_swarm,
        session.diagnosis_summary,
        settings,
        funnel=session.paradox_funnel,
    )
    session.strategy_space = new_space
    # новое пространство решений делает старое досье неактуальным: оно было под другой развилкой
    session.dossier = None
    session.stage = "routes_ready"
    session.updated_at = utc_now()
    store.touch(
        session,
        "routes_generated",
        f"Strategy_Architect собрал {len(new_space.routes)} маршрутов "
        f"({run_info.mode}, {run_info.model}, {run_info.latency_ms} мс).",
    )
    if note:
        store.touch(session, "routes_note", note[:300])
    return session, [run_info], False


def select_route(
    session: SessionFile,
    route_id: str,
    user_note: str | None = None,
) -> SessionFile:
    """Фиксирует выбор маршрута и переводит сессию в готовность к досье."""
    space = session.strategy_space
    if space is None or not space.routes:
        raise RoutesNotReady("Сначала построй маршруты: /routes/generate.")
    route = next((item for item in space.routes if item.id == route_id), None)
    if route is None:
        raise RouteNotFound(f"Маршрута {route_id} нет в текущем пространстве решений.")
    note = (user_note or "").strip() or None
    session.strategy_space = space.model_copy(
        deep=True,
        update={
            "status": "selected",
            "selected_route_id": route.id,
            "user_route_note": note,
        },
    )
    session.stage = "routes_selected"
    session.updated_at = utc_now()
    # другой маршрут — другой рычаг: старое досье больше не описывает решение
    if session.dossier is not None:
        session.dossier = None
    store.touch(
        session,
        "route_selected",
        f"Выбран маршрут {route.id} — «{route.title[:160]}»"
        + (f"; уточнение: {note[:160]}" if note else "."),
    )
    return session
