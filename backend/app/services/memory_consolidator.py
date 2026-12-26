"""Агент 5 — Memory_Consolidator: контракт с моделью и уборка патча.

Модуль ничего не пишет в профиль: он собирает промпт, вызывает ``llm_client.call_structured``
(тот же путь, что у Агентов 1–4, mock-режим подхватывается сам) и проверяет, что ответ —
именно список операций с обоснованием, а не пересказ сессии.
"""

from __future__ import annotations

from pydantic import ConfigDict, model_validator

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

MAX_OPERATIONS = 24


class Agent5ContractError(RuntimeError):
    """Модель вернула патч, который нельзя безопасно применить к профилю."""


def _strict_patch_model() -> type[MemoryPatch]:
    """Схема с двумя дополнительными требованиями: обоснование у каждой операции и лимит размера."""

    class _Patch(MemoryPatch):
        model_config = ConfigDict(extra="ignore")

        @model_validator(mode="after")
        def _check_patch(self) -> "_Patch":
            if self.operations_count() > MAX_OPERATIONS:
                raise ValueError(f"слишком большой патч: {self.operations_count()} операций, максимум {MAX_OPERATIONS}")
            ops = [
                *self.trait_ops,
                *self.nuance_ops,
                *self.contradiction_ops,
                *self.blind_spot_ops,
                *self.asset_ops,
            ]
            missing = [op.op for op in ops if not (op.reason or "").strip()]
            if missing:
                raise ValueError("у каждой операции должно быть поле reason — на каком сигнале сессии она основана")
            return self

    _Patch.__name__ = "MemoryPatch"
    return _Patch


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
    return patch, _run_info(result)
