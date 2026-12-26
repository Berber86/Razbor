"""Агент 2 — Swarm_Generator: рой ортогональных гипотез по 4 срезам.

Модуль отвечает за контракт, а не за «творчество»: он строит промпт, вызывает LLM через
``llm_client.call_structured`` (тот же путь, что у Агента 1 — mock-режим подхватывается сам),
проверяет точное число гипотез и раскладку по срезам, чистит формулировки и переводит
``initial_priority`` в стартовые веса.
"""

from __future__ import annotations

import logging
import math
import re
from collections import Counter

from pydantic import ConfigDict, model_validator

from .. import config
from ..schemas import (
    Agent2Output,
    FinalContextPayload,
    LLMRunInfo,
    LLMSettings,
    ParadoxFunnel,
    SwarmHypothesis,
    SwarmHypothesisDraft,
    SwarmSlice,
    UserProfile,
)
from . import llm_client, prompts, weight_engine

logger = logging.getLogger("razbor.swarm")

SLICES: tuple[SwarmSlice, ...] = (
    "root_anomaly_and_reframing",
    "strategy_and_mechanics",
    "attribution_and_illusions",
    "hidden_context_and_payoff",
)

SLICE_LABELS: dict[str, str] = {
    "root_anomaly_and_reframing": "корневой узел / ложный фасад",
    "strategy_and_mechanics": "механика и стратегия",
    "attribution_and_illusions": "искажения оценки",
    "hidden_context_and_payoff": "скрытая выгода и перенос",
}

ROOT_SLICE: SwarmSlice = "root_anomaly_and_reframing"
# Срезы, где пересказ уже названного вслух считается «попугайством».
PARROT_GUARDED_SLICES: tuple[SwarmSlice, ...] = ("attribution_and_illusions", "hidden_context_and_payoff")
FACT_OVERLAP_LIMIT = 3
ANOMALY_OVERLAP_LIMIT = 2

TITLE_LIMIT = 360
TITLE_MIN_WORDS = 10
TITLE_MAX_WORDS = 30
TITLE_TAIL = "и это удерживает текущий тупик, пока механизм приносит скрытую выгоду"


class Agent2ContractError(RuntimeError):
    """Модель вернула рой, который нельзя привести к контракту."""


def _stems(text: str) -> set[str]:
    return {word[:5] for word in re.findall(r"[а-яёa-z0-9]+", text.lower()) if len(word) > 2}


def _text(draft: SwarmHypothesisDraft) -> str:
    return f"{draft.title} {draft.description}"


def _overlap(left: str, right: str) -> int:
    return len(_stems(left) & _stems(right))


def _verified_texts(context: FinalContextPayload) -> list[str]:
    """100%-факты рамки: пересказывать их в рое запрещено."""
    texts: list[str] = []
    for entry in context.verified_constraints:
        texts.extend(entry.answers or [])
        if entry.parameter:
            texts.append(entry.parameter)
    return [text for text in texts if len(text.strip()) >= 6]


def _admission_texts(context: FinalContextPayload) -> list[str]:
    return [item.thesis for item in context.self_reported_admissions if item.thesis.strip()]


def _anomaly_texts(context: FinalContextPayload) -> list[str]:
    return [f"{item.anomaly} {item.why_it_matters}" for item in context.structural_anomalies]


GOING_DEEPER_MARKERS = (
    "почему",
    "признани",
    "уже назва",
    "что удерживает",
    "глубже",
    "механизм",
    "фасад",
    "корень",
    "аномали",
)


def _goes_deeper(draft: SwarmHypothesisDraft) -> bool:
    """Гипотеза не пересказывает факт, а спрашивает, почему он не меняет поведение."""
    lowered = _text(draft).lower()
    return any(marker in lowered for marker in GOING_DEEPER_MARKERS)


def _restates_fact(draft: SwarmHypothesisDraft, context: FinalContextPayload) -> str | None:
    """Если гипотеза — только пересказ установленного факта, возвращает этот факт."""
    if _goes_deeper(draft):
        return None
    text = _text(draft)
    for fact in _verified_texts(context):
        if _overlap(text, fact) >= FACT_OVERLAP_LIMIT:
            return fact
    return None


def _parrots_admission(draft: SwarmHypothesisDraft, context: FinalContextPayload) -> str | None:
    """Если «открытие» собрано из собственных слов человека — возвращает этот тезис."""
    if draft.slice not in PARROT_GUARDED_SLICES or _goes_deeper(draft):
        return None
    text = _text(draft)
    for thesis in _admission_texts(context):
        if _overlap(text, thesis) >= FACT_OVERLAP_LIMIT:
            return thesis
    return None


def _attacks_anomaly(draft: SwarmHypothesisDraft, context: FinalContextPayload) -> bool:
    """Гипотеза первого среза должна бить в структурную аномалию, а не в тему запроса."""
    text = _text(draft)
    for anomaly in _anomaly_texts(context):
        if _overlap(text, anomaly) >= ANOMALY_OVERLAP_LIMIT:
            return True
    keywords = ("фасад", "корень", "аномали", "структурн", "фундамент", "не сходится", "выжива")
    lowered = text.lower()
    return any(word in lowered for word in keywords)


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


ROOT_ANGLES: tuple[tuple[str, str], ...] = (
    (
        "Запрос как фасад: что не сходится",
        "Возможно, человек решает не ту задачу: {anomaly} {why}",
    ),
    (
        "Корень выше по течению",
        "Поломка может начинаться раньше заявленной темы: {anomaly} {why}",
    ),
    (
        "Сначала база, потом решение",
        "Проверяется фундамент, без которого любой план не выполняется: {anomaly} {why}",
    ),
    (
        "Что держит выживание прямо сейчас",
        "Корень может быть в текущем обеспечении, а не в выборе: {anomaly} {why}",
    ),
    (
        "Абстрактный план как способ не начинать",
        "Обещание будущего действия может заменять конструкцию: {anomaly} {why}",
    ),
    (
        "Симптом выбран вместо причины",
        "Заявленная тема может быть следствием более базовой поломки: {anomaly} {why}",
    ),
    (
        "Цена смены рамки",
        "Проверяется, что человек теряет, если корень окажется не в теме запроса: {anomaly} {why}",
    ),
    (
        "Ложный фасад запроса",
        "Формулировка может защищать от более базового разговора: {anomaly} {why}",
    ),
)

DEPTH_TEMPLATES: dict[str, tuple[tuple[str, str], ...]] = {
    "strategy_and_mechanics": (
        (
            "Признание не меняет конструкцию",
            "Человек уже видит часть картины, но механика решения прежняя: шаг остаётся без срока, "
            "критерия и цены провала — поэтому знание не превращается в действие.",
        ),
        (
            "Тактика вместо правила",
            "Меняется отдельный ход, а правило, которое возвращает ситуацию в исходную точку, "
            "остаётся нетронутым.",
        ),
    ),
    "attribution_and_illusions": (
        (
            "Знание есть, поведение прежнее",
            "Тезис уже назван вслух, поэтому вопрос не в осознании: что удерживает действие при "
            "ясном знании и почему признание не меняет выбор.",
        ),
        (
            "Признание как способ закрыть тему",
            "Проговорённая правда работает как индульгенция: после неё становится легче, а поведение "
            "не меняется — проверяется именно этот обмен.",
        ),
    ),
    "hidden_context_and_payoff": (
        (
            "Названная выгода прикрывает вторую",
            "Пользователь назвал одну выгоду — значит, есть вторая, о которой он молчит: "
            "её и надо проверить, иначе разбор останется на поверхности.",
        ),
        (
            "Что нельзя произнести, пока проблема не решена",
            "Сохранять нерешённость выгодно там, где разговор опаснее симптома: проверяется, "
            "какой разговор откладывается вместе с решением.",
        ),
    ),
}

DEFAULT_ANOMALY_TEXT = (
    "Рамка запроса не проверена: формулировка может быть следствием, а не корнем."
)


def _words(text: str) -> list[str]:
    return [word for word in re.sub(r"\s+", " ", text).strip().split(" ") if word]


def _normalize_title(title: str, description: str = "") -> str:
    """10–30 слов: механизм → почему он блокирует выход.

    Модель может дать короткую телеграмму («Ставка на рывок») — разворачиваем её
    описанием и хвостом причины, чтобы карточка радара читалась без клика.
    """
    words = _words(title)
    if len(words) < TITLE_MIN_WORDS and description:
        words.extend(_words(description))
    if len(words) < TITLE_MIN_WORDS:
        words.extend(_words(TITLE_TAIL))
    text = " ".join(words[:TITLE_MAX_WORDS]).strip(" ,;:—-")
    return text[:TITLE_LIMIT].strip() or "Без названия"


def _unique_title(title: str, used: set[str]) -> str:
    base = _normalize_title(title)
    candidate = base
    suffix = 1
    while candidate.lower() in used:
        suffix += 1
        words = _words(base)[: TITLE_MAX_WORDS - 2]
        candidate = f"{' '.join(words)} · {suffix}"
    used.add(candidate.lower())
    return candidate


def _fallback_draft(
    slice_name: SwarmSlice,
    context: FinalContextPayload,
    seed: int,
    used: set[str],
) -> SwarmHypothesisDraft:
    """Детерминированная замена: не пересказ факта и не попугайство, но рабочий материал."""
    if slice_name == ROOT_SLICE:
        anomalies = context.structural_anomalies or []
        anomaly = anomalies[seed % len(anomalies)] if anomalies else None
        anomaly_text = anomaly.anomaly if anomaly else DEFAULT_ANOMALY_TEXT
        why = anomaly.why_it_matters if anomaly else "Корень может лежать выше по течению, чем заявленная тема."
        title, template = ROOT_ANGLES[seed % len(ROOT_ANGLES)]
        description = template.format(anomaly=anomaly_text, why=why)[:600]
        return SwarmHypothesisDraft(
            slice=slice_name,
            title=_unique_title(_normalize_title(title, description), used),
            description=description,
            initial_priority=6 + seed % 3,
        )

    templates = DEPTH_TEMPLATES.get(slice_name) or DEPTH_TEMPLATES["strategy_and_mechanics"]
    title, description = templates[seed % len(templates)]
    description = description[:600]
    return SwarmHypothesisDraft(
        slice=slice_name,
        title=_unique_title(_normalize_title(title, description), used),
        description=description,
        initial_priority=5 + seed % 3,
    )


def _repair_drafts(
    drafts: list[SwarmHypothesisDraft],
    context: FinalContextPayload,
    per_slice: int,
) -> tuple[list[SwarmHypothesisDraft], list[str]]:
    """Жёсткие инварианты без падения сессии: факты не пересказываются, попугайство не проходит.

    Возвращает исправленный рой и список сработавших правил для лога.
    """
    used = {re.sub(r"\s+", " ", draft.title.strip().lower()) for draft in drafts}
    repaired: list[SwarmHypothesisDraft] = []
    notes: list[str] = []
    seed = 0
    for draft in drafts:
        fact = _restates_fact(draft, context)
        if fact:
            notes.append(f"факт вынесен из роя: {draft.title} ~ {fact[:60]}")
            repaired.append(_fallback_draft(draft.slice, context, seed, used))
            seed += 1
            continue
        thesis = _parrots_admission(draft, context)
        if thesis:
            notes.append(f"анти-попугай: {draft.title} ~ {thesis[:60]}")
            repaired.append(_fallback_draft(draft.slice, context, seed, used))
            seed += 1
            continue
        repaired.append(draft)

    need = math.ceil(per_slice / 2)
    attacking = len([d for d in repaired if d.slice == ROOT_SLICE and _attacks_anomaly(d, context)])
    if attacking < need:
        candidates = [
            index
            for index, draft in enumerate(repaired)
            if draft.slice == ROOT_SLICE and not _attacks_anomaly(draft, context)
        ]
        for index in candidates[: need - attacking]:
            notes.append(f"корневой срез усилен: {repaired[index].title}")
            repaired[index] = _fallback_draft(ROOT_SLICE, context, seed, used)
            seed += 1

    normalized: list[SwarmHypothesisDraft] = []
    used_titles: set[str] = set()
    for draft in repaired:
        title = _normalize_title(draft.title, draft.description)
        if title.lower() in used_titles:
            title = _unique_title(title, used_titles)
        else:
            used_titles.add(title.lower())
        normalized.append(draft.model_copy(update={"title": title}))
    return normalized, notes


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
    funnel: ParadoxFunnel | None = None,
) -> tuple[list[SwarmHypothesis], LLMRunInfo, str]:
    """Возвращает (рой, метаданные вызова, заметку модели)."""
    per_slice = weight_engine.per_slice(count)
    model = _model_for(count, per_slice)

    result = llm_client.call_structured(
        system_prompt=prompts.agent2_system_prompt(),
        user_prompt=prompts.agent2_user_prompt(context, profile, count, per_slice, funnel),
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

    drafts, guard_notes = _repair_drafts(drafts, context, per_slice)
    if guard_notes:
        logger.warning("agent 2 contract repair: %s", "; ".join(guard_notes[:6]))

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
    note = output.swarm_note.strip()
    if guard_notes:
        note = (note + f" [контракт: {len(guard_notes)} правок]").strip()[:400]
    return swarm, run_info, note
