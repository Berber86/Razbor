"""Агент 2 — Swarm_Generator: рой ортогональных гипотез по 4 срезам.

Модуль отвечает за контракт, а не за «творчество»: он строит промпт, вызывает LLM через
``llm_client.call_structured`` (тот же путь, что у Агента 1 — mock-режим подхватывается сам),
проверяет точное число гипотез и раскладку по срезам, чистит формулировки и переводит
``initial_priority`` в стартовые веса.
"""

from __future__ import annotations

import re
from collections import Counter

from pydantic import ConfigDict, model_validator

from .. import config
from ..schemas import (
    Agent2Output,
    FinalContextPayload,
    LLMRunInfo,
    LLMSettings,
    SwarmHypothesis,
    SwarmHypothesisDraft,
    SwarmSlice,
    UserProfile,
)
from . import llm_client, prompts, weight_engine

SLICES: tuple[SwarmSlice, ...] = (
    "reality_and_resources",
    "strategy_and_mechanics",
    "attribution_and_illusions",
    "hidden_context_and_payoff",
)

SLICE_LABELS: dict[str, str] = {
    "reality_and_resources": "реальность и ресурсы",
    "strategy_and_mechanics": "стратегия и механика",
    "attribution_and_illusions": "атрибуция и иллюзии",
    "hidden_context_and_payoff": "скрытый контекст и выгода",
}

TITLE_LIMIT = 90


class Agent2ContractError(RuntimeError):
    """Модель вернула рой, который нельзя привести к контракту."""


def _model_for(total: int, per_slice: int) -> type[Agent2Output]:
    """Схема с жёстким числом гипотез: расхождение валится внутри call_structured и уходит на ремонт-ретрай."""

    class _SwarmOutput(Agent2Output):
        model_config = ConfigDict(extra="ignore")

        @model_validator(mode="after")
        def _check_swarm(self) -> "_SwarmOutput":
            if len(self.hypotheses) != total:
                raise ValueError(f"нужно ровно {total} гипотез, пришло {len(self.hypotheses)}")
            counts = Counter(h.slice for h in self.hypotheses)
            wrong = [
                f"{slice_name}: {counts.get(slice_name, 0)} вместо {per_slice}"
                for slice_name in SLICES
                if counts.get(slice_name, 0) != per_slice
            ]
            if wrong:
                raise ValueError(
                    f"раскладка по срезам неверная (по {per_slice} на срез) — " + "; ".join(wrong)
                )
            titles = [re.sub(r"\s+", " ", h.title.strip().lower()) for h in self.hypotheses]
            duplicates = [title for title, count in Counter(titles).items() if count > 1]
            if duplicates:
                raise ValueError("гипотезы дублируются по смыслу заголовка: " + "; ".join(duplicates[:3]))
            return self

    _SwarmOutput.__name__ = "Agent2Output"
    return _SwarmOutput


def _clean_title(raw: str) -> str:
    title = re.sub(r"\s+", " ", raw.strip()).strip(" -—–:;,.!")
    if len(title) > TITLE_LIMIT:
        title = title[:TITLE_LIMIT].rsplit(" ", 1)[0].rstrip(" ,;:-—")
    return title or "Без названия"


def _clean_description(raw: str) -> str:
    text = re.sub(r"\s+", " ", raw.strip())
    return text[:600]


def generate(
    context: FinalContextPayload,
    profile: UserProfile,
    count: int,
    settings: LLMSettings | None = None,
) -> tuple[list[SwarmHypothesis], LLMRunInfo, str]:
    """Возвращает (рой, метаданные вызова, заметку модели)."""
    per_slice = weight_engine.per_slice(count)
    model = _model_for(count, per_slice)

    result = llm_client.call_structured(
        system_prompt=prompts.agent2_system_prompt(),
        user_prompt=prompts.agent2_user_prompt(context, profile, count, per_slice),
        json_schema=model.model_json_schema(),
        schema_model=model,
        settings=settings,
        timeout_seconds=config.agent2_timeout_seconds(),
    )

    output = Agent2Output.model_validate(result.data)
    drafts: list[SwarmHypothesisDraft] = []
    for draft in output.hypotheses:
        drafts.append(
            draft.model_copy(
                update={
                    "title": _clean_title(draft.title),
                    "description": _clean_description(draft.description),
                    "profile_anchor": (draft.profile_anchor or None) and draft.profile_anchor.strip()[:120],
                }
            )
        )

    if len(drafts) != count:
        raise Agent2ContractError(f"рой собран неверно: {len(drafts)} гипотез вместо {count}")

    counts = Counter(d.slice for d in drafts)
    for slice_name in SLICES:
        if counts.get(slice_name, 0) != per_slice:
            raise Agent2ContractError(
                f"срез {slice_name}: {counts.get(slice_name, 0)} гипотез вместо {per_slice}"
            )

    swarm = weight_engine.build_swarm(drafts, count)
    run_info = LLMRunInfo(
        mode=result.mode,
        provider=result.provider,
        model=result.model,
        latency_ms=max(result.latency_ms, 1),
        attempts=result.attempts,
        response_format=result.response_format,
        request_id=result.request_id,
    )
    return swarm, run_info, output.swarm_note.strip()
