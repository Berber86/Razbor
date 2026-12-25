"""Агент 3 — InfoGain_Selector: зонды и дискретные вердикты.

Два режима одного агента:

* ``next_probe`` — сформулировать следующий зонд, который раскалывает массу верхних гипотез;
* ``evaluate_answer`` — перевести ответ пользователя в дискретные вердикты по гипотезам.

Числа здесь не считаются: веса двигает ``weight_engine``. Модуль только чистит контракт,
подставляет фиксированные кнопки для ``direct_fork`` и отбрасывает ссылки на несуществующие id.
"""

from __future__ import annotations

import math
import re

from .. import config
from ..schemas import (
    Agent3ProbeOutput,
    Agent3VerdictsOutput,
    FinalContextPayload,
    LLMRunInfo,
    LLMSettings,
    Probe,
    ProbeAnswer,
    ProbeOption,
    ProbeStep,
    SwarmHypothesis,
    Verdict,
)
from . import llm_client, prompts, weight_engine

VERDICT_WEIGHT: dict[Verdict, float] = {
    "refute_hard": 0.05,
    "refute_soft": 0.35,
    "neutral": 1.0,
    "support_soft": 2.2,
    "support_hard": 4.5,
}

FORK_OPTIONS: tuple[tuple[str, str], ...] = (
    ("hit", "Попал в точку"),
    ("partial", "Частично"),
    ("miss", "Вообще мимо"),
)

OPTION_ID_RE = re.compile(r"[^a-z0-9_]+")


class Agent3ContractError(RuntimeError):
    """Зонд не удалось привести к рабочему виду."""


def _slug(raw: str, fallback: str) -> str:
    slug = OPTION_ID_RE.sub("_", raw.lower()).strip("_")[:32]
    return slug or fallback


def _active_ids(swarm: list[SwarmHypothesis]) -> list[str]:
    return [h.id for h in swarm if h.status == "active"]


def _top_ids(swarm: list[SwarmHypothesis], limit: int) -> list[str]:
    return [h.id for h in weight_engine.sorted_by_weight(swarm)[:limit]]


def _filter_ids(ids: list[str], known: set[str]) -> list[str]:
    seen: list[str] = []
    for raw in ids:
        clean = raw.strip().upper()
        if clean in known and clean not in seen:
            seen.append(clean)
    return seen


def _build_probe(output: Agent3ProbeOutput, swarm: list[SwarmHypothesis], step: int) -> Probe:
    known = set(_active_ids(swarm))
    if not known:
        raise Agent3ContractError("нет активных гипотез: зонд не на что наводить")

    top = _top_ids(swarm, 4)
    targets = _filter_ids(output.target_hypothesis_ids, known) or top[:3]

    if output.probe_type == "direct_fork":
        options = [
            ProbeOption(id=oid, label=label, target_hypothesis_ids=targets[:2] or top[:2])
            for oid, label in FORK_OPTIONS
        ]
    else:
        options = []
        for index, option in enumerate(output.options[:4]):
            option_targets = _filter_ids(option.target_hypothesis_ids, known) or [top[index % len(top)]]
            label = re.sub(r"\s+", " ", option.label.strip())[:180]
            if len(label) < 3:
                continue
            options.append(
                ProbeOption(
                    id=_slug(option.id, f"card_{index + 1}"),
                    label=label,
                    target_hypothesis_ids=option_targets,
                )
            )
        # чистим дубли id, сохраняя порядок
        unique: dict[str, ProbeOption] = {}
        for option in options:
            unique.setdefault(option.id, option)
        options = list(unique.values())
        if len(options) < 3:
            raise Agent3ContractError(f"провокационных карточек {len(options)} — нужно 3–4")

    question = re.sub(r"\s+", " ", output.question.strip())[:240]
    if len(question) < 5:
        raise Agent3ContractError("вопрос зонда пустой")

    covered: list[str] = []
    for option in options:
        for hid in option.target_hypothesis_ids:
            if hid not in covered:
                covered.append(hid)

    return Probe(
        step=step,
        probe_type=output.probe_type,
        question=question,
        why_this_split=re.sub(r"\s+", " ", output.why_this_split.strip())[:400],
        options=options,
        target_hypothesis_ids=covered or targets,
        allow_free_text=True,
    )


def next_probe(
    context: FinalContextPayload,
    swarm: list[SwarmHypothesis],
    history: list[ProbeStep],
    step: int,
    count: int,
    settings: LLMSettings | None = None,
) -> tuple[Probe, LLMRunInfo]:
    min_probes, max_probes = weight_engine.probe_limits(count)
    result = llm_client.call_structured(
        system_prompt=prompts.agent3_system_prompt(),
        user_prompt=prompts.agent3_probe_user_prompt(context, swarm, history, step, min_probes, max_probes),
        json_schema=Agent3ProbeOutput.model_json_schema(),
        schema_model=Agent3ProbeOutput,
        settings=settings,
        timeout_seconds=config.agent3_timeout_seconds(),
    )
    output = Agent3ProbeOutput.model_validate(result.data)
    probe = _build_probe(output, swarm, step)
    return probe, _run_info(result)


def evaluate_answer(
    context: FinalContextPayload,
    probe: Probe,
    answer: ProbeAnswer,
    swarm: list[SwarmHypothesis],
    settings: LLMSettings | None = None,
) -> tuple[Agent3VerdictsOutput, LLMRunInfo, dict[str, Verdict]]:
    """Возвращает (сырой разбор, метаданные, карта вердиктов по активным гипотезам)."""
    answer_payload = {
        "option_ids": answer.option_ids,
        "chosen_labels": [o.label for o in probe.options if o.id in answer.option_ids],
        "free_text": answer.free_text,
        "nothing_fits": answer.nothing_fits,
    }
    result = llm_client.call_structured(
        system_prompt=prompts.agent3_system_prompt(),
        user_prompt=prompts.agent3_verdicts_user_prompt(context, probe, answer_payload, swarm),
        json_schema=Agent3VerdictsOutput.model_json_schema(),
        schema_model=Agent3VerdictsOutput,
        settings=settings,
        timeout_seconds=config.agent3_timeout_seconds(),
    )
    output = Agent3VerdictsOutput.model_validate(result.data)

    known = set(_active_ids(swarm))
    verdicts: dict[str, Verdict] = {}
    for entry in output.verdicts:
        hid = entry.hypothesis_id.strip().upper()
        if hid not in known:
            continue
        # если модель дала два вердикта по одной гипотезе — оставляем самый резкий сигнал
        current = verdicts.get(hid)
        if current is None or abs(math.log(VERDICT_WEIGHT[entry.verdict])) > abs(math.log(VERDICT_WEIGHT[current])):
            verdicts[hid] = entry.verdict

    return output, _run_info(result), verdicts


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
