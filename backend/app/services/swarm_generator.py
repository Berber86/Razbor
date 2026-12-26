"""Агент 2 — Swarm_Generator: безквотный рой ортогональных гипотез.

Модуль отвечает за контракт, а не за «творчество»: он строит промпт, вызывает LLM через
``llm_client.call_structured`` (тот же путь, что у Агента 1 — mock-режим подхватывается сам),
проверяет только общее число гипотез, чистит формулировки и переводит
``initial_priority`` в стартовые веса. Распределение по шести категориям свободное:
никаких квот «по N на срез» здесь нет.
"""

from __future__ import annotations

import logging
import re
from collections import Counter

from pydantic import ConfigDict, Field, model_validator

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
    "root_reframing",
    "economics_and_resources",
    "strategy_and_mechanics",
    "risk_and_constraints",
    "cognitive_trap",
    "hidden_payoff",
)

SLICE_LABELS: dict[str, str] = {
    "root_reframing": "корень / смена рамки",
    "economics_and_resources": "экономика и ресурсы",
    "strategy_and_mechanics": "стратегия и механика",
    "risk_and_constraints": "реальные риски и среда",
    "cognitive_trap": "когнитивная петля",
    "hidden_payoff": "скрытая выгода / перенос",
}

ROOT_SLICE: SwarmSlice = "root_reframing"
# Категории, где пересказ уже названного вслух считается «попугайством».
PARROT_GUARDED_SLICES: tuple[SwarmSlice, ...] = ("cognitive_trap", "hidden_payoff")
FACT_OVERLAP_LIMIT = 3
ANOMALY_OVERLAP_LIMIT = 2

TITLE_LIMIT = 360
TITLE_MIN_WORDS = 10
TITLE_MAX_WORDS = 30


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
    for fact in _established_texts(context):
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


def _model_for(total: int) -> type[Agent2Output]:
    """Схема с жёстким общим числом гипотез, но без квот по категориям.

    Расхождение по ``total`` валится внутри ``call_structured`` и уходит на ремонт-ретрай.
    Распределение по шести категориям проверяется только на допустимость значений схемой:
    любая категория может быть пустой, если в ней нет реальной неопределённости.
    """

    class _SwarmOutput(Agent2Output):
        model_config = ConfigDict(extra="ignore")
        hypotheses: list[SwarmHypothesisDraft] = Field(min_length=total, max_length=total)

        @model_validator(mode="after")
        def _check_swarm(self) -> "_SwarmOutput":
            if len(self.hypotheses) != total:
                raise ValueError(f"нужно ровно {total} гипотез, пришло {len(self.hypotheses)}")
            titles = [re.sub(r"\s+", " ", h.title.strip().lower()) for h in self.hypotheses]
            duplicates = [title for title, count in Counter(titles).items() if count > 1]
            if duplicates:
                raise ValueError("гипотезы дублируются по смыслу заголовка: " + "; ".join(duplicates[:3]))
            return self

    _SwarmOutput.__name__ = "Agent2Output"
    return _SwarmOutput


def _words(text: str) -> list[str]:
    return [word for word in re.sub(r"\s+", " ", text).strip().split(" ") if word]


def _normalize_title(title: str, description: str = "") -> str:
    """10–30 слов: механизм → почему он блокирует выход.

    Модель может дать короткую телеграмму («Ставка на рывок») — разворачиваем её
    описанием, но не добавляем шаблонный хвост. Если и описание не помогло,
    ``_draft_issues`` отправит рой на один LLM-retry.
    """
    words = _words(title)
    if len(words) < TITLE_MIN_WORDS and description:
        words.extend(_words(description))
    text = " ".join(words[:TITLE_MAX_WORDS]).strip(" ,;:—-")
    return text[:TITLE_LIMIT].strip()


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


def _established_texts(context: FinalContextPayload) -> list[str]:
    """100%-факты рамки, которые нельзя пересказывать как «открытие».

    Смысловой guard намеренно ограничен verified_constraints: истины и закрытые аномалии
    парадоксов запрещены к пересказу промптом, но их overlap с длинным заголовком слишком
    шумный для жёсткого автоматического запрета. Живой рой не должен падать из-за
    формулировки, которая копает глубже, но лексически пересекается с уже названным.
    """
    return _verified_texts(context)


def _normalize_drafts(drafts: list[SwarmHypothesisDraft]) -> list[SwarmHypothesisDraft]:
    """Раскрывает короткие заголовки описанием; дубли разводит только по факту совпадения."""
    used: set[str] = set()
    normalized: list[SwarmHypothesisDraft] = []
    for draft in drafts:
        title = _normalize_title(draft.title, draft.description)
        if title.lower() in used:
            title = _unique_title(title, used)
        else:
            used.add(title.lower())
        normalized.append(draft.model_copy(update={"title": title}))
    return normalized


def _draft_issues(
    drafts: list[SwarmHypothesisDraft],
    context: FinalContextPayload,
    per_slice: int | None = None,
) -> list[str]:
    """Возвращает замечания к рою. Любое замечание — повод на один LLM-retry, не повод для шаблона.

    ``per_slice`` принимается только для совместимости со старыми вызовами и не влияет
    на проверку: квоты по категориям удалены.
    """
    _ = per_slice
    issues: list[str] = []
    for draft in drafts:
        fact = _restates_fact(draft, context)
        if fact:
            issues.append(f"пересказ установленного факта: «{draft.title}» ~ «{fact[:80]}»")
            continue
        thesis = _parrots_admission(draft, context)
        if thesis:
            issues.append(f"попугайство собственных слов: «{draft.title}» ~ «{thesis[:80]}»")
        if len(_words(draft.title)) < TITLE_MIN_WORDS:
            issues.append(
                f"заголовок короче {TITLE_MIN_WORDS} слов: «{draft.title}» — нужен механизм → блокировка"
            )

    root_drafts = [d for d in drafts if d.slice == ROOT_SLICE]
    attacking = len([d for d in root_drafts if _attacks_anomaly(d, context)])
    if _anomaly_texts(context) and root_drafts and attacking == 0:
        issues.append(
            "ни одна гипотеза root_reframing не называет скрытый механизм открытой аномалии: "
            "корневая версия должна бить в аномалию, а не пересказывать тему запроса"
        )
    return issues


def _clean_title(raw: str) -> str:
    title = re.sub(r"\s+", " ", raw.strip()).strip(" -—–:;,.!")
    if len(title) > TITLE_LIMIT:
        title = title[:TITLE_LIMIT].rsplit(" ", 1)[0].rstrip(" ,;:-—")
    return title


def _clean_description(raw: str) -> str:
    text = re.sub(r"\s+", " ", raw.strip())
    return text[:600]


def _call_agent2(
    context: FinalContextPayload,
    profile: UserProfile,
    count: int,
    model: type[Agent2Output],
    settings: LLMSettings | None,
    funnel: ParadoxFunnel | None,
    repair_notes: list[str] | None = None,
) -> tuple[list[SwarmHypothesisDraft], Agent2Output, object, list[str]]:
    result = llm_client.call_structured(
        system_prompt=prompts.agent2_system_prompt(),
        user_prompt=prompts.agent2_user_prompt(
            context, profile, count, funnel=funnel, repair_notes=repair_notes
        ),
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

    drafts = _normalize_drafts(drafts)
    issues = _draft_issues(drafts, context)
    return drafts, output, result, issues


def generate(
    context: FinalContextPayload,
    profile: UserProfile,
    count: int,
    settings: LLMSettings | None = None,
    funnel: ParadoxFunnel | None = None,
) -> tuple[list[SwarmHypothesis], LLMRunInfo, str]:
    """Возвращает (рой, метаданные вызова, заметку модели).

    Никаких захардкоженных гипотез: при нарушении смысловых инвариантов — ровно один
    повторный вызов LLM с перечнем замечаний. Если и он не прошёл, сессия падает
    контрактной ошибкой, а не подмешивает шаблоны в живой рой.
    """
    model = _model_for(count)

    try:
        drafts, output, result, issues = _call_agent2(
            context, profile, count, model, settings, funnel
        )
    except llm_client.LLMContractError as exc:
        # Формат/число гипотез не прошли схему: один автоматический повтор через LLM,
        # без детерминированной «догенерации» и без шаблонов.
        logger.warning("agent 2 schema retry: %s", str(exc)[:240])
        drafts, output, result, issues = _call_agent2(
            context,
            profile,
            count,
            model,
            settings,
            funnel,
            repair_notes=[f"предыдущий ответ не прошёл контракт схемы: {str(exc)[:200]}"],
        )
    retry_used = False
    if issues:
        retry_used = True
        logger.warning("agent 2 semantic retry: %s", "; ".join(issues[:6]))
        drafts, output, result, retry_issues = _call_agent2(
            context, profile, count, model, settings, funnel, repair_notes=issues
        )
        if retry_issues:
            raise Agent2ContractError(
                "рой не прошёл смысловой контракт после одного повтора: " + "; ".join(retry_issues[:4])
            )

    if len(drafts) != count:
        raise Agent2ContractError(f"рой собран неверно: {len(drafts)} гипотез вместо {count}")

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
    if retry_used:
        note = (note + " [контракт: 1 повтор после смысловых замечаний]").strip()[:400]
    return swarm, run_info, note
