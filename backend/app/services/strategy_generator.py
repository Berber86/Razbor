"""Strategy_Architect: пространство решений из проверенных фактов, без терапевтических клише.

Модуль отвечает за контракт, а не за «творчество»: строит промпт, вызывает тот же
``llm_client.call_structured``, проверяет 2–3 ортогональных маршрута и один раз повторяет
вызов при смысловом нарушении. Шаблонных маршрутов здесь нет: если модель не дала
пространство решений, сессия падает контрактной ошибкой, а не подменяет его заглушкой.
"""

from __future__ import annotations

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
    issues = _semantic_issues(output, context)
    if issues:
        raise StrategyContractError("; ".join(issues))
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
    except (StrategyContractError, llm_client.LLMContractError):
        try:
            output, result = _call_agent6(context, profile, swarm, diagnosis, settings, funnel)
        except (StrategyContractError, llm_client.LLMContractError) as retry_exc:
            raise StrategyContractError(
                "Strategy_Architect не дал пространство решений после повтора: "
                f"{retry_exc}"
            ) from retry_exc
    routes = [_clean_route(route) for route in output.routes]
    summary = [_clean(line, SUMMARY_LIMIT) for line in output.hard_constraints_summary if _clean(line, SUMMARY_LIMIT)]
    if len(routes) < 2:
        raise StrategyContractError("нужно минимум два принципиально разных маршрута")
    if not summary:
        raise StrategyContractError("сводка жёстких ограничений пустая после очистки")
    for route in routes:
        if len(route.title) < 8 or len(route.core_mechanism) < 20:
            raise StrategyContractError(f"маршрут {route.id} пустой после очистки")
        if len(route.honest_cost_and_risks) < 20 or len(route.first_condition) < 5:
            raise StrategyContractError(f"маршрут {route.id}: не названа честная цена или условие старта")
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
