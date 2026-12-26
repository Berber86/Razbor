"""Агент 5 — Memory_Consolidator: контракт с моделью и уборка патча.

Модуль ничего не пишет в профиль: он собирает промпт, вызывает ``llm_client.call_structured``
(тот же путь, что у Агентов 1–4, mock-режим подхватывается сам) и нормализует патч операций.
Отсутствие ``reason`` и превышение мягкого лимита операций логируются, но не отклоняют ответ.
"""

from __future__ import annotations

import logging

from .. import config
from ..schemas import (
    DiagnosisSummary,
    Dossier,
    FinalContextPayload,
    LLMRunInfo,
    LLMSettings,
    MemoryPatch,
    ParadoxFunnel,
    ProbeStep,
    StrategySpace,
    SwarmHypothesis,
    UserProfile,
)
from . import llm_client, prompts

logger = logging.getLogger("razbor.memory")

MAX_OPERATIONS = 24


class Agent5ContractError(RuntimeError):
    """Модель вернула патч, который нельзя безопасно применить к профилю."""


def _strict_patch_model() -> type[MemoryPatch]:
    """Совместимость: схема патча больше не содержит смысловых валидаторов.

    ``reason`` и лимит операций остаются правилами промпта. Валидный JSON с патчем
    всегда доходит до применения; расхождения пишутся в лог через ``patch_warnings``.
    """
    return MemoryPatch


def patch_warnings(patch: MemoryPatch) -> list[str]:
    """Soft-диагностика патча: не влияет на применение и не отклоняет ответ модели."""
    warnings: list[str] = []
    count = patch.operations_count()
    if count > MAX_OPERATIONS:
        warnings.append(f"патч больше рекомендации: {count} операций при мягком лимите {MAX_OPERATIONS}")
    ops = [
        *patch.trait_ops,
        *patch.nuance_ops,
        *patch.contradiction_ops,
        *patch.blind_spot_ops,
        *patch.asset_ops,
    ]
    missing = [op.op for op in ops if not (op.reason or "").strip()]
    if missing:
        warnings.append("операции без reason: " + ", ".join(missing[:8]))
    for warning in warnings:
        logger.warning("agent 5 soft issue: %s", warning)
    return warnings


def _run_info(result) -> LLMRunInfo:
    return LLMRunInfo(
        mode=result.mode,
        provider=result.provider,
        model=result.model,
        latency_ms=max(result.latency_ms, 1),
        attempts=result.attempts,
        response_format=result.response_format,
        request_id=result.request_id,
    )


def consolidate(
    context: FinalContextPayload,
    profile: UserProfile,
    swarm: list[SwarmHypothesis],
    history: list[ProbeStep],
    diagnosis: DiagnosisSummary | None,
    dossier: Dossier | None,
    reconsolidation: bool = False,
    settings: LLMSettings | None = None,
    raw_query: str = "",
    funnel: ParadoxFunnel | None = None,
    strategy_space: StrategySpace | None = None,
) -> tuple[MemoryPatch, LLMRunInfo]:
    """Извлекает патч памяти из завершённой сессии. Профиль не меняет."""
    model = _strict_patch_model()
    result = llm_client.call_structured(
        system_prompt=prompts.agent5_system_prompt(),
        user_prompt=prompts.agent5_user_prompt(
            context,
            profile,
            swarm,
            history,
            diagnosis,
            dossier,
            reconsolidation=reconsolidation,
            raw_query=raw_query,
            funnel=funnel,
            strategy_space=strategy_space,
        ),
        json_schema=model.model_json_schema(),
        schema_model=model,
        settings=settings,
        timeout_seconds=config.agent5_timeout_seconds(),
        max_tokens=config.agent5_max_tokens(),
    )
    patch = MemoryPatch.model_validate(result.data)
    patch_warnings(patch)
    return patch, _run_info(result)
