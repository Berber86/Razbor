"""Strategy_Architect: пространство решений из проверенных фактов, без терапевтических клише.

Модуль отвечает за контракт, а не за «творчество»: строит промпт, вызывает тот же
``llm_client.call_structured``, очищает 2–3 маршрута и логирует смысловые расхождения.
Ретрай остаётся только для структурного сбоя (невалидный JSON/схема или пустой массив
маршрутов); контентные замечания не отменяют валидный ответ.
"""

from __future__ import annotations

import logging
import re

from .. import config
from ..schemas import (
    DiagnosisSummary,
    FinalContextPayload,
    LLMRunInfo,
    LLMSettings,
    ParadoxFunnel,
    StrategyArchitectOutput,
    StrategyRoute,
    StrategySpace,
    SwarmHypothesis,
    UserProfile,
)
from . import dossier_plan, llm_client, prompts

logger = logging.getLogger("razbor.strategy")

TITLE_LIMIT = 240
MECHANISM_LIMIT = 1200
BUYS_LIMIT = 600
RISK_LIMIT = 1200
CONDITION_LIMIT = 600
SUMMARY_LIMIT = 220


class StrategyContractError(RuntimeError):
    """Модель вернула маршруты, которые нельзя привести к контракту."""


def _clean(text: str, limit: int) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()[:limit]


def _normalized(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "").strip().lower())


def _semantic_issues(output: StrategyArchitectOutput, context: FinalContextPayload) -> list[str]:
    """Смысловые инварианты: разные ставки, а не три редакции одного совета."""
    issues: list[str] = []
    titles = [_normalized(route.title) for route in output.routes]
    if len(titles) != len(set(titles)):
        issues.append("маршруты повторяют один и тот же заголовок")
    mechanisms = [_normalized(route.core_mechanism) for route in output.routes]
    if len(mechanisms) != len(set(mechanisms)):
        issues.append("маршруты повторяют один и тот же механизм")
    if len(output.routes) == 3:
        words = [set(re.findall(r"[a-zа-яё]{4,}", title)) for title in titles]
        for left in range(len(words)):
            for right in range(left + 1, len(words)):
                if words[left] and words[right]:
                    overlap = len(words[left] & words[right]) / min(len(words[left]), len(words[right]))
                    if overlap >= 0.8:
                        issues.append("три маршрута звучат как косметические варианты одного")
                        break
    if not output.hard_constraints_summary:
        issues.append("не заполнена сводка жёстких ограничений: неизвестность нельзя выдавать за безопасность")
    if dossier_plan.feasibility_blocker(context) is not None and not any(
        route.feasibility_verdict == "requires_blocker_zero" for route in output.routes
    ):
        issues.append(
            "есть физический Блокер 0, но ни один маршрут не помечен requires_blocker_zero: "
            "нельзя выдавать неисполнимое за выполнимое сейчас"
        )
    return issues


def _clean_route(route: StrategyRoute) -> StrategyRoute:
    return route.model_copy(
        update={
            "title": _clean(route.title, TITLE_LIMIT),
            "core_mechanism": _clean(route.core_mechanism, MECHANISM_LIMIT),
            "what_it_buys": _clean(route.what_it_buys, BUYS_LIMIT),
            "honest_cost_and_risks": _clean(route.honest_cost_and_risks, RISK_LIMIT),
            "first_condition": _clean(route.first_condition, CONDITION_LIMIT),
        }
    )


def _call_agent6(
    context: FinalContextPayload,
    profile: UserProfile,
    swarm: list[SwarmHypothesis],
    diagnosis: DiagnosisSummary | None,
    settings: LLMSettings | None,
    funnel: ParadoxFunnel | None,
) -> tuple[StrategyArchitectOutput, object]:
    result = llm_client.call_structured(
        system_prompt=prompts.strategy_architect_system_prompt(),
        user_prompt=prompts.strategy_architect_user_prompt(
            context, profile, swarm, diagnosis, funnel=funnel
        ),
        json_schema=StrategyArchitectOutput.model_json_schema(),
        schema_model=StrategyArchitectOutput,
        settings=settings,
        timeout_seconds=config.agent6_timeout_seconds(),
    )
    output = StrategyArchitectOutput.model_validate(result.data)
    if not output.routes:
        # Пустой массив — структурный сбой: просим модель ответить ещё раз.
        raise llm_client.LLMContractError("Strategy_Architect вернул пустой массив маршрутов")
    issues = _semantic_issues(output, context)
    if issues:
        logger.warning("agent 6 soft issues (без ретрая): %s", "; ".join(issues[:8]))
    return output, result


def generate(
    context: FinalContextPayload,
    profile: UserProfile,
    swarm: list[SwarmHypothesis],
    diagnosis: DiagnosisSummary | None,
    settings: LLMSettings | None = None,
    funnel: ParadoxFunnel | None = None,
) -> tuple[StrategySpace, LLMRunInfo, str]:
    """Возвращает (пространство решений, метаданные вызова, заметку)."""
    if diagnosis is None:
        raise StrategyContractError("маршруты строятся после остановки воронки: нет итога диагностики")
    try:
        output, result = _call_agent6(context, profile, swarm, diagnosis, settings, funnel)
    except llm_client.LLMContractError as exc:
        # Ретрай только для структурного сбоя: невалидный JSON/схема или пустые маршруты.
        logger.warning("agent 6 schema retry: %s", str(exc)[:240])
        try:
            output, result = _call_agent6(context, profile, swarm, diagnosis, settings, funnel)
        except llm_client.LLMContractError as retry_exc:
            raise StrategyContractError(
                "Strategy_Architect не дал пространство решений после повтора: "
                f"{retry_exc}"
            ) from retry_exc
    routes = [_clean_route(route) for route in output.routes]
    # В интерфейсе ровно три слота R1–R3. Лишние маршруты не роняют ответ —
    # просто не показываются; id дублей разводим по свободным слотам.
    if len(routes) > 3:
        logger.warning("agent 6: маршрутов %s — показываем первые три", len(routes))
        routes = routes[:3]
    used_ids: set[str] = set()
    free_ids = ["R1", "R2", "R3"]
    for route in routes:
        if route.id not in free_ids or route.id in used_ids:
            replacement = next((rid for rid in free_ids if rid not in used_ids), "R3")
            logger.warning("agent 6: неизвестный/дублирующий id маршрута %s — заменён на %s", route.id, replacement)
            route.id = replacement
        used_ids.add(route.id)
    summary = [_clean(line, SUMMARY_LIMIT) for line in output.hard_constraints_summary if _clean(line, SUMMARY_LIMIT)]
    # Длина, «пустота» и число маршрутов — стилистические правила промпта. Они попадают
    # в лог, но не отменяют валидный JSON и не запускают повторный вызов.
    if len(routes) < 2:
        logger.warning("agent 6: маршрутов меньше двух (%s) — принимаем как есть", len(routes))
    if not summary:
        logger.warning("agent 6: сводка жёстких ограничений пустая — принимаем как есть")
    for route in routes:
        short = [
            name
            for name, ok in (
                ("title", len(route.title) >= 8),
                ("core_mechanism", len(route.core_mechanism) >= 20),
                ("honest_cost_and_risks", len(route.honest_cost_and_risks) >= 20),
                ("first_condition", len(route.first_condition) >= 5),
            )
            if not ok
        ]
        if short:
            logger.warning("agent 6: маршрут %s короче рекомендаций в полях %s", route.id, ", ".join(short))
    space = StrategySpace(
        status="ready",
        hard_constraints_summary=summary[:6],
        routes=routes,
    )
    run_info = LLMRunInfo(
        mode=result.mode,
        provider=result.provider,
        model=result.model,
        latency_ms=max(result.latency_ms, 1),
        attempts=result.attempts,
        response_format=result.response_format,
        request_id=result.request_id,
    )
    return space, run_info, f"Собрано маршрутов: {len(routes)}."
