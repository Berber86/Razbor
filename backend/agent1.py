"""
Agent 1 — Context_Gap_Analyzer.

Единственная ответственность на Итерации 1: принять короткий запрос, вскрыть
сказанное и недосказанное, и упаковать недостающий контекст.

Поведение:
  * USE_MOCK_LLM=true  -> локальная доменная эвристика (_mock_analyze),
                          чтобы весь интерфейс и сохранение работали без ключей.
  * USE_MOCK_LLM=false -> вызов call_structured() с системным промптом Агента 1.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from llm_client import USE_MOCK_LLM, call_structured
from schemas import (
    CalibrationSchema,
    ChipGroup,
    ChipOption,
    FinalContextPayload,
    InitialExtraction,
    LinguisticMarker,
    OptionalQuestion,
    ProfileContradiction,
    ProfileInsights,
    StartAnalysis,
    start_analysis_schema,
)

_PROMPT_PATH = Path(__file__).parent / "prompts" / "context_gap_analyzer.md"


# --------------------------------------------------------------------------- #
# Public API
# --------------------------------------------------------------------------- #
def analyze(query: str, profile: Dict[str, Any]) -> StartAnalysis:
    """Возвращает первичный разбор + UI-пакет калибровки."""
    if USE_MOCK_LLM:
        return _mock_analyze(query, profile)

    system_prompt = _load_prompt()
    user_prompt = _build_user_prompt(query, profile)
    schema = start_analysis_schema()
    data = call_structured(system_prompt, user_prompt, schema)
    return StartAnalysis.model_validate(data)


def build_final_payload(
    *,
    session_id: str,
    created_at: str,
    raw_query: str,
    extraction: InitialExtraction,
    calibration_schema: CalibrationSchema,
    profile: Dict[str, Any],
    selected_chips: Dict[str, Any],
    optional_answers: Dict[str, str],
    skipped: bool,
) -> FinalContextPayload:
    """Валидирует и объединяет всё в итоговый SessionContextPayload (Итерация 1)."""
    insights = _profile_insights(profile, extraction, raw_query)
    summary = _synthesize_summary(
        raw_query, extraction, calibration_schema, insights, skipped
    )

    return FinalContextPayload(
        session_id=session_id,
        created_at=created_at,
        raw_query=raw_query,
        domain=extraction.domain,
        problem_type=extraction.problem_type,
        urgency_level=extraction.urgency_level,
        explicit_facts=extraction.explicit_facts,
        linguistic_analysis=extraction.linguistic_markers,
        context_gaps=extraction.context_gaps,
        profile_insights=insights,
        calibration={
            "chips": selected_chips,
            "optional_answers": optional_answers,
            "skipped": skipped,
        },
        agent_summary=summary,
        ready_for_next_stage=True,
    )


# --------------------------------------------------------------------------- #
# Helpers: prompt + user prompt
# --------------------------------------------------------------------------- #
def _load_prompt() -> str:
    return _PROMPT_PATH.read_text(encoding="utf-8")


def _build_user_prompt(query: str, profile: Dict[str, Any]) -> str:
    return (
        "raw_query:\n\"\"\"\n"
        + query.strip()
        + "\n\"\"\"\n\nuser_profile.json:\n"
        + json.dumps(profile, ensure_ascii=False, indent=2)
    )


# --------------------------------------------------------------------------- #
# Mock: domain-aware эвристика
# --------------------------------------------------------------------------- #
_DOMAIN_KEYWORDS: Dict[str, List[str]] = {
    "career": ["работа", "карьер", "начальник", "босс", "офис", "увольн", "зарплат", "проект", "коллег", "найм", "должность"],
    "business": ["бизнес", "стартап", "продаж", "клиент", "прибыль", "компани", "масштаб", "инвест"],
    "finance": ["деньг", "долг", "ипотек", "кредит", "накоплени", "бюджет", "инвестиц", "финанс"],
    "relationships": ["отношени", "партнёр", "партнер", "жен", "муж", "семь", "друг", "любов", "расставан", "свекр", "родител"],
    "health": ["здоров", "устал", "сон", "депресс", "вес", "болезн", "энерги", "выгор", "псих"],
    "education": ["учеб", "университет", "курс", "экзамен", "диплом", "школ"],
    "life-decision": ["переезд", "решен", "выбор", "сомнева", "смен", "риск"],
}

_PROBLEM_KEYWORDS: Dict[str, List[str]] = {
    "avoidance": ["пытаюсь", "стараюсь", "должен", "надо", "нужно", "обязан", "приходится", "заставля"],
    "conflict": ["ссор", "конфликт", "спор", "руга", "против", "напряг"],
    "procrastination": ["откладываю", "завтра", "потом", "всё время", "опять", "снова"],
    "dependency": ["завиш", "иждив", "алкогол", "зависим"],
    "stuck-decision": ["не знаю", "сомневаюсь", "выбор", "решить", "тупик", "буксую", "застрял", "не могу решить"],
}

_URGENCY_KEYWORDS: Dict[str, List[str]] = {
    "critical": ["критич", "срочно", "уже поздно", "рухн", "немедленно", "горит"],
    "high": ["завтра", "сегодня", "сейчас", "успеть", "дедлайн", "крайний срок"],
    "medium": ["скоро", "недел", "месяц"],
}

_MARKER_RULES = [
    ("passive-voice / перекладывание ответственности",
     ["меня заставля", "приходится", "сложилось так", "получается что", "так вышло", "вынужден", "обстоятельства застав"],
     "Говорящий выводит себя из позиции субъекта: решение как бы принимают за него. Кто на самом деле у руля?"),
    ("absolute / искажение реальности",
     ["всегда", "никогда", "невозможно", "никто", "все ", "никого"],
     "Чёрно-белое искажение. 'Всегда/никогда' почти всегда ложь, закрывающая варианты."),
    ("external locus of control",
     ["должен", "надо", "нужно", "обязан", "придётся", "придется"],
     "Внешний локус: действие продиктовано 'должен', а не выбором. Откуда взялось это 'должен'?"),
    ("имитация усилий без результата",
     ["пытаюсь", "стараюсь", "опять", "снова"],
     "Усилие заявлено, но результат нулевой. Пытается ли он решать или просто 'старается, чтобы успокоить совесть'?"),
    ("избегание владения",
     ["сам не понимаю", "не знаю почему", "не понимаю", "так получилось"],
     "Отказ от авторства ситуации. 'Сам не понимаю' — способ снять с себя ответственность за выбор."),
]

# Кандидаты в «белые пятна»: gap + ключевые слова профиля, которые его закрывают.
_GAP_CANDIDATES = [
    ("Финансовая подушка на случай, если решение ударит по деньгам.", ["финанс", "деньг", "долг", "ипотек", "кредит", "накоплени", "бюджет", "зарплат"]),
    ("Кто реально принимает решение — тот, кто жалуется, или кто-то ещё.", ["решен", "решать", "решение"]),
    ("Цена ошибки: что конкретно рухнет, если вариант не сработает.", ["ставк", "риск", "цена", "последств"]),
    ("Жёсткий срок / дедлайн, после которого цена резко растёт.", ["срок", "дедлайн", "время", "дата"]),
    ("Физический ресурс и энергия прямо сейчас — не на нуле ли батарейка.", ["энерги", "устал", "выгор", "здоров", "сон"]),
]

_CHIP_POOL = [
    ChipGroup(id="decision_owner", label="Кто решает", multi=False, options=[
        ChipOption(id="me", label="Я"), ChipOption(id="other", label="Другой"),
        ChipOption(id="together", label="Мы вместе"), ChipOption(id="unknown", label="Пока неясно"),
    ]),
    ChipGroup(id="stakes", label="Цена ошибки", multi=False, options=[
        ChipOption(id="low", label="Низкая"), ChipOption(id="medium", label="Средняя"),
        ChipOption(id="high", label="Высокая"), ChipOption(id="critical", label="Критична"),
    ]),
    ChipGroup(id="timeline", label="Срок", multi=False, options=[
        ChipOption(id="tomorrow", label="Завтра"), ChipOption(id="week", label="Неделя"),
        ChipOption(id="month", label="Месяц"), ChipOption(id="none", label="Нет дедлайна"),
    ]),
    ChipGroup(id="buffer", label="Фин. подушка", multi=False, options=[
        ChipOption(id="reserve", label="Есть запас"), ChipOption(id="zero", label="На нуле"),
        ChipOption(id="minus", label="В минусе"), ChipOption(id="not_mine", label="Не моё"),
    ]),
    ChipGroup(id="energy", label="Ресурс/энергия", multi=False, options=[
        ChipOption(id="full", label="Полный"), ChipOption(id="mid", label="Средний"),
        ChipOption(id="low", label="На исходе"), ChipOption(id="burnt", label="Выгорел"),
    ]),
]

_OPTIONAL_POOL = [
    OptionalQuestion(id="who_hurt", question="Кого на самом деле больше всего заденет твое решение?"),
    OptionalQuestion(id="lost_if_fixed", question="Какую выгоду ты потеряешь, если проблема решится завтра?"),
    OptionalQuestion(id="fear", question="Чего ты на самом деле боишься лишиться, если начнёшь действовать?"),
]


def _count_hits(text: str, keywords: List[str]) -> int:
    return sum(1 for k in keywords if k in text)


def _detect(text: str, mapping: Dict[str, List[str]], default: str) -> str:
    best, best_score = default, 0
    for key, kws in mapping.items():
        score = _count_hits(text, kws)
        if score > best_score:
            best, best_score = key, score
    return best


def _scan_markers(text: str) -> List[LinguisticMarker]:
    found: List[LinguisticMarker] = []
    for marker_type, patterns, interp in _MARKER_RULES:
        for p in patterns:
            if p in text:
                found.append(LinguisticMarker(marker=marker_type, quote=p, interpretation=interp))
                break
    return found


def _active_nuances(profile: Dict[str, Any]) -> List[Dict[str, Any]]:
    nuances = profile.get("life_nuances", []) or []
    now = datetime.now(timezone.utc)
    active = []
    for n in nuances:
        exp = n.get("expires_at")
        if exp:
            try:
                if datetime.fromisoformat(exp.replace("Z", "+00:00")) < now:
                    continue
            except Exception:
                pass
        active.append(n)
    return active


def _mock_analyze(query: str, profile: Dict[str, Any]) -> StartAnalysis:
    q = query.lower()

    domain = _detect(q, _DOMAIN_KEYWORDS, "other")
    problem_type = _detect(q, _PROBLEM_KEYWORDS, "stuck-decision")
    urgency = _detect(q, _URGENCY_KEYWORDS, "low")
    if urgency == "low":
        urgency = "medium"  # без явных маркеров срочности — умеренно по умолчанию

    markers = _scan_markers(q)

    # Явные факты: берём предложения длиной > 3 слов как заявленные факты.
    explicit_facts = [s.strip() for s in query.split(".") if len(s.strip().split()) > 3]
    if not explicit_facts:
        explicit_facts = [query.strip()]

    # Белые пятна: отсекаем те, что уже закрыты актуальным профилем.
    active = _active_nuances(profile)
    profile_blob = " ".join(str(n.get("fact", "")).lower() for n in active)
    gaps: List[str] = []
    for gap, covers in _GAP_CANDIDATES:
        if not any(k in profile_blob for k in covers):
            gaps.append(gap)
    gaps = gaps[:5] or [g for g, _ in _GAP_CANDIDATES][:4]

    contradictions = _detect_profile_contradictions(query, q, profile, domain)

    extraction = InitialExtraction(
        domain=domain,
        problem_type=problem_type,
        urgency_level=urgency,
        explicit_facts=explicit_facts,
        linguistic_markers=markers,
        context_gaps=gaps,
        profile_contradictions=contradictions,
    )

    calibration = CalibrationSchema(
        chip_groups=_CHIP_POOL,
        optional_questions=_OPTIONAL_POOL[:2],
    )

    return StartAnalysis(initial_extraction=extraction, calibration_schema=calibration)


def _detect_profile_contradictions(
    query: str, q: str, profile: Dict[str, Any], domain: str
) -> List[ProfileContradiction]:
    out: List[ProfileContradiction] = []
    for c in profile.get("contradictions_and_defenses", []) or []:
        declared = str(c.get("declared", "")).lower()
        observed = str(c.get("observed_pattern", "")).lower()
        # если запрос перекликается с заявленным или наблюдаемым паттерном
        if _count_hits(q, declared.split()) or domain in observed or domain in declared:
            out.append(ProfileContradiction(
                profile_fact=c.get("declared", ""),
                observed=c.get("observed_pattern", ""),
                note=f"Ты заявлял '{c.get('declared','')}', но паттерн '{c.get('observed_pattern','')}' "
                     f"всё ещё жив. Очередное 'решение' — не самообман ли это?",
            ))
        if len(out) >= 2:
            break
    return out


# --------------------------------------------------------------------------- #
# Profile insights + synthesis (общий код для mock и real)
# --------------------------------------------------------------------------- #
def _profile_insights(
    profile: Dict[str, Any], extraction: InitialExtraction, raw_query: str
) -> ProfileInsights:
    q = raw_query.lower()
    active = _active_nuances(profile)

    pulled: List[str] = []
    for n in active:
        fact = n.get("fact", "")
        category = n.get("category", "")
        if fact and (_count_hits(q, fact.lower().split()[:6]) or category in q or not fact):
            pulled.append(f"[{category or 'nuance'}] {fact}")
    # всегда подтягиваем самые жёсткие актуальные ограничения как контекст
    if not pulled:
        for n in active[:3]:
            pulled.append(f"[{n.get('category','nuance')}] {n.get('fact','')}")

    blind: List[str] = []
    for b in profile.get("blind_spots", []) or []:
        note = b.get("note", "")
        dom = b.get("domain", "")
        if dom in q or dom == extraction.domain or not dom:
            blind.append(note)

    return ProfileInsights(
        pulled_facts=pulled,
        contradictions=extraction.profile_contradictions,
        blind_spots=blind,
    )


def _synthesize_summary(
    raw_query: str,
    extraction: InitialExtraction,
    calibration_schema: CalibrationSchema,
    insights: ProfileInsights,
    skipped: bool,
) -> str:
    bits: List[str] = []
    bits.append(
        f"Домен: {extraction.domain}, тип тупика: {extraction.problem_type}, "
        f"срочность: {extraction.urgency_level}."
    )
    if extraction.linguistic_markers:
        bits.append(
            "Между строк: "
            + "; ".join(m.marker.split(" / ")[0] for m in extraction.linguistic_markers)
            + "."
        )
    if insights.pulled_facts:
        bits.append("Из профиля подтянуто: " + " ".join(insights.pulled_facts[:2]) + ".")
    if insights.contradictions:
        bits.append("Зафиксировано противоречие с профилем — проверь, не повторяешь ли старый паттерн.")
    if skipped:
        bits.append(
            "Калибровка пропущена: контекст собран только из запроса и профиля, "
            "белые пятна реальности остались незакрытыми — следующий этап пойдёт вслепую."
        )
    else:
        bits.append("Контекст упакован: блиц-калибровка зафиксировала рамку реальности.")
    return " ".join(bits)
