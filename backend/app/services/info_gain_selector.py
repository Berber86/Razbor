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
    MutatedHypothesisDraft,
    Probe,
    ProbeAnswer,
    ProbeOption,
    ProbeStep,
    SwarmHypothesis,
    Verdict,
)
from . import llm_client, prompts, weight_engine

# Множители живут в одном месте: сравнение вердиктов и веса не должны разъезжаться.
VERDICT_WEIGHT: dict[Verdict, float] = weight_engine.VERDICT_MULTIPLIERS
SUPPORT: tuple[Verdict, ...] = ("support_soft", "support_hard")
REFUTE: tuple[Verdict, ...] = ("refute_soft", "refute_hard")

FORK_OPTIONS: tuple[tuple[str, str], ...] = (
    ("hit", "Попал в точку"),
    ("partial", "Частично"),
    ("miss", "Вообще мимо"),
)

OPTION_ID_RE = re.compile(r"[^a-z0-9_]+")

# Мутация разрешена только когда пользователь реально вбросил новый эмпирический факт,
# а не написал «не знаю» или пару слов эмоций.
MUTATION_MIN_TEXT = 15
FACT_MARKERS: tuple[str, ...] = (
    "показ",
    "показал",
    "юзер",
    "пользовател",
    "клиент",
    "плат",
    "продаж",
    "оплат",
    "звон",
    "отказ",
    "запуст",
    "сделал",
    "отправил",
    "написал",
    "опросил",
    "тест",
    "лендинг",
    "заявк",
    "выручк",
    "доход",
    "заработ",
    "потрат",
    "кредит",
    "долг",
    "нанял",
    "увол",
    "переезд",
    "болезн",
    "врач",
    "ребён",
    "ребен",
    "декрет",
    "развод",
    "месяц",
    "недел",
)


class Agent3ContractError(RuntimeError):
    """Зонд не удалось привести к рабочему виду."""


def _slug(raw: str, fallback: str) -> str:
    slug = OPTION_ID_RE.sub("_", raw.lower()).strip("_")[:32]
    return slug or fallback


def _active_ids(swarm: list[SwarmHypothesis]) -> list[str]:
    return [h.id for h in swarm if h.status == "active"]


def _living_ids(swarm: list[SwarmHypothesis]) -> list[str]:
    return [h.id for h in swarm if h.status != "eliminated"]


def _probe_targets(swarm: list[SwarmHypothesis]) -> list[str]:
    """Зонд наводится на зону неопределённости; если её нет — на всё живое."""
    return _active_ids(swarm) or _living_ids(swarm)


def _top_ids(swarm: list[SwarmHypothesis], limit: int) -> list[str]:
    return [h.id for h in weight_engine.sorted_by_weight(swarm)[:limit]]


def _filter_ids(ids: list[str], known: set[str]) -> list[str]:
    seen: list[str] = []
    for raw in ids:
        clean = raw.strip().upper()
        if clean in known and clean not in seen:
            seen.append(clean)
    return seen


def _linked_ids(option: ProbeOption) -> list[str]:
    """Гипотезы, которые карточка представляет. Для старых зондов — target_hypothesis_ids."""
    return option.linked_hypothesis_ids or option.target_hypothesis_ids


def _build_probe(output: Agent3ProbeOutput, swarm: list[SwarmHypothesis], step: int) -> Probe:
    targets_ids = _probe_targets(swarm)
    known = set(targets_ids)
    if not known:
        raise Agent3ContractError("нет живых гипотез: зонд не на что наводить")

    top = _top_ids(swarm, 4)
    targets = _filter_ids(output.target_hypothesis_ids, known) or top[:3]

    if output.probe_type == "direct_fork":
        fork_targets = targets[:2] or top[:2]
        options = [
            ProbeOption(
                id=oid,
                label=label,
                target_hypothesis_ids=fork_targets,
                linked_hypothesis_ids=fork_targets,
            )
            for oid, label in FORK_OPTIONS
        ]
    else:
        options = []
        for index, option in enumerate(output.options[:4]):
            option_targets = _filter_ids(option.target_hypothesis_ids, known) or [top[index % len(top)]]
            # linked_hypothesis_ids — «кого представляет карточка»: по ним и считаются вердикты
            linked = _filter_ids(option.linked_hypothesis_ids, known) or option_targets
            label = re.sub(r"\s+", " ", option.label.strip())[:180]
            if len(label) < 3:
                continue
            options.append(
                ProbeOption(
                    id=_slug(option.id, f"card_{index + 1}"),
                    label=label,
                    target_hypothesis_ids=option_targets,
                    linked_hypothesis_ids=linked,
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


def apply_answer_guards(
    probe: Probe,
    answer: ProbeAnswer,
    swarm: list[SwarmHypothesis],
    verdicts: dict[str, Verdict],
) -> tuple[dict[str, Verdict], list[str]]:
    """Детерминированно дочиняет вердикты модели до правил карточек и развилки.

    Модель может оставить `neutral` у карточки, которую пользователь отверг, или механически
    бустить цель при «Частично». Здесь это исправляется без доверия к LLM — сигнал воронки
    не должен зависеть от аккуратности модели.
    """
    known = {h.id for h in swarm if h.status != "eliminated"}
    all_ids = {h.id for h in swarm}
    # вердикты по вычеркнутым сохраняем: support реабилитирует гипотезу, refute/neutral ничего не меняют
    result: dict[str, Verdict] = {hid: v for hid, v in verdicts.items() if hid in all_ids}
    notes: list[str] = []
    selected = [option for option in probe.options if option.id in set(answer.option_ids)]
    unselected = [option for option in probe.options if option.id not in set(answer.option_ids)]
    selected_linked = {hid for option in selected for hid in _linked_ids(option) if hid in known}
    unselected_linked = {hid for option in unselected for hid in _linked_ids(option) if hid in known}
    text = answer.free_text.strip()

    if probe.probe_type == "provocation_cards":
        for hid in sorted(selected_linked):
            current = result.get(hid, "neutral")
            if current in REFUTE and text:
                continue  # текст пользователя сильнее выбранной карточки — не перебиваем
            if current not in SUPPORT:
                result[hid] = "support_soft"
                notes.append(f"{hid}: выбранная карточка → support_soft")
        for hid in sorted(unselected_linked - selected_linked):
            current = result.get(hid, "neutral")
            if current in REFUTE:
                continue
            result[hid] = "refute_soft"
            notes.append(f"{hid}: карточка не выбрана → refute_soft")

    elif probe.probe_type == "direct_fork":
        targets = {hid for hid in probe.target_hypothesis_ids if hid in known}
        chosen = {option.id for option in selected}
        if "hit" in chosen:
            for hid in sorted(targets):
                if result.get(hid, "neutral") not in SUPPORT:
                    result[hid] = "support_soft"
                    notes.append(f"{hid}: «попал в точку» → support_soft")
        elif "miss" in chosen:
            for hid in sorted(targets):
                if result.get(hid, "neutral") not in REFUTE:
                    result[hid] = "refute_soft"
                    notes.append(f"{hid}: «вообще мимо» → refute_soft")
        elif "partial" in chosen:
            for hid in sorted(targets):
                current = result.get(hid, "neutral")
                if text:
                    # «Частично» + текст: автоматический буст запрещён, цель максимум neutral
                    if current in SUPPORT:
                        result[hid] = "neutral"
                        notes.append(f"{hid}: «частично» с текстом — буст снят, neutral")
                elif current == "support_hard":
                    result[hid] = "support_soft"
                    notes.append(f"{hid}: «частично» без текста — максимум support_soft")

    return result, notes


def evaluate_answer(
    context: FinalContextPayload,
    probe: Probe,
    answer: ProbeAnswer,
    swarm: list[SwarmHypothesis],
    settings: LLMSettings | None = None,
) -> tuple[Agent3VerdictsOutput, LLMRunInfo, dict[str, Verdict]]:
    """Возвращает (сырой разбор, метаданные, карта вердиктов, заметки детерминированных правок)."""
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

    known = {h.id for h in swarm}
    verdicts: dict[str, Verdict] = {}
    for entry in output.verdicts:
        hid = entry.hypothesis_id.strip().upper()
        if hid not in known:
            continue
        # если модель дала два вердикта по одной гипотезе — оставляем самый резкий сигнал
        current = verdicts.get(hid)
        if current is None or abs(math.log(VERDICT_WEIGHT[entry.verdict])) > abs(math.log(VERDICT_WEIGHT[current])):
            verdicts[hid] = entry.verdict

    verdicts, guard_notes = apply_answer_guards(probe, answer, swarm, verdicts)
    return output, _run_info(result), verdicts, guard_notes


def mutation_allowed(answer: ProbeAnswer) -> bool:
    """Мутация роя — только под существенно новый факт в свободном тексте."""
    text = answer.free_text.strip()
    if len(text) < MUTATION_MIN_TEXT:
        return False
    lowered = text.lower()
    return bool(re.search(r"\d", text)) or any(marker in lowered for marker in FACT_MARKERS)


def apply_mutations(
    swarm: list[SwarmHypothesis],
    drafts: list[MutatedHypothesisDraft],
    answer: ProbeAnswer,
) -> tuple[list[SwarmHypothesis], list[str]]:
    """Добавляет гипотезы, рождённые новым фактом. Без факта мутация не применяется."""
    if not drafts:
        return swarm, []
    if not mutation_allowed(answer):
        return swarm, []
    cleaned: list[MutatedHypothesisDraft] = []
    for draft in drafts[: weight_engine.MUTATIONS_PER_STEP]:
        title = re.sub(r"\s+", " ", draft.title.strip())[:120]
        description = re.sub(r"\s+", " ", draft.description.strip())[:600]
        if len(title) < 6 or len(description) < 10:
            continue
        cleaned.append(draft.model_copy(update={"title": title, "description": description}))
    swarm, notes = weight_engine.add_mutations(swarm, cleaned)
    return swarm, notes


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
