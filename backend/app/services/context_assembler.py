"""Сборка итогового SessionContextPayload.

Здесь нет вызова LLM: этап 1 обязан быть детерминированным. Мы валидируем
ответы калибровки, склеиваем их с запросом, первичным разбором и релевантными
фактами профиля, считаем полноту контекста и пишем заметки для следующего этапа.
"""

from __future__ import annotations

import re
from datetime import datetime

from ..schemas import (
    CalibrationAnswers,
    CalibrationSchema,
    Completeness,
    ConstraintEntry,
    FinalContextPayload,
    InitialExtraction,
    NotProvidedField,
    OpenAnswerRead,
    ProfileFactInPlay,
    UserProfile,
    utc_now,
)
from . import structural_detector

IMPACT_WEIGHT = {"critical": 3, "important": 2, "nice_to_know": 1}

CATEGORY_PARAMETER: dict[str, str] = {
    "finance": "Финансовая подушка",
    "dependents": "Кто зависит от дохода",
    "housing": "Жилищные обязательства",
    "employment": "Текущая занятость",
    "energy": "Реальный ресурс",
    "options": "План Б",
    # канон Итерации 4: параметр рамки для записи профиля
    "obligations": "Иждивенцы и обязательства",
    "relationships": "Семья и отношения",
    "health": "Здоровье и ресурс",
    "career": "Работа и занятость",
}

# Что превращает фразу из запроса в факт рамки, а не в намерение. Желания сюда не попадают.
FACTUAL_MARKER_RE = re.compile(
    r"\d|ноль|нулев|без\s+дохода|плач|плат|долж|жив[уёе]|работ|зарабат|получа|иждивен|аренд|ипотек|кредит"
    r"|развод|увол|сократ|декрет|болезн|диагноз",
    re.IGNORECASE,
)


class CalibrationValidationError(ValueError):
    def __init__(self, message: str, details: list[str] | None = None):
        super().__init__(message)
        self.details = details or []


def validate_answers(schema: CalibrationSchema, answers: CalibrationAnswers) -> None:
    """Строгая проверка: чужие группы, чужие опции, лишние выборы в single-choice."""
    errors: list[str] = []
    groups = {g.id: g for g in schema.chip_groups}

    if answers.skipped:
        return

    for group_id, option_ids in answers.selected_chips.items():
        group = groups.get(group_id)
        if group is None:
            errors.append(f"неизвестная группа чипсов: {group_id!r}")
            continue
        valid = {o.id for o in group.options}
        unknown = [oid for oid in option_ids if oid not in valid]
        if unknown:
            errors.append(f"{group_id}: неизвестные варианты {unknown}; допустимо {sorted(valid)}")
        if group.mode == "single" and len(option_ids) > 1:
            errors.append(f"{group_id}: single-choice, получено {len(option_ids)} ответов")
        if len(set(option_ids)) != len(option_ids):
            errors.append(f"{group_id}: повторяющиеся варианты")

    question_ids = {q.id for q in schema.optional_questions}
    for question_id in answers.optional_answers:
        if question_id not in question_ids:
            errors.append(f"неизвестный опциональный вопрос: {question_id!r}")

    if errors:
        raise CalibrationValidationError("calibration answers failed validation", errors)


def _stem_word(word: str) -> str:
    return word[:5]


def _stems(text: str) -> set[str]:
    return {_stem_word(t) for t in re.findall(r"[а-яёa-z0-9]+", text.lower()) if len(t) > 2}


def _relevant_blind_spots(profile: UserProfile, query: str, extraction: InitialExtraction) -> list[ProfileFactInPlay]:
    """Слепые зоны попадают в payload только если запрос их реально задевает."""
    query_stems = _stems(query) | _stems(extraction.domain) | _stems(extraction.stuck_type_note)
    result: list[ProfileFactInPlay] = []
    for spot in profile.blind_spots:
        if not (query_stems & _stems(f"{spot.domain} {spot.hypothesis}")):
            continue
        result.append(
            ProfileFactInPlay(
                layer="blind_spots",
                id=spot.id,
                headline=f"Слепая зона: {spot.domain}",
                detail=spot.hypothesis,
                weight=None,
                why_it_matters="Это подозрение из прошлых касаний, а не факт. Проверяется открытым зондом, не считается данностью.",
            )
        )
    return result[:2]


def _profile_facts(
    profile: UserProfile, extraction: InitialExtraction, query: str
) -> tuple[list[ProfileFactInPlay], list[ConstraintEntry]]:
    facts: list[ProfileFactInPlay] = []
    constraints: list[ConstraintEntry] = []
    nuances = {n.id: n for n in profile.life_nuances}
    traits = {t.id: t for t in profile.traits_and_cognitive}
    contradictions = {c.id: c for c in profile.contradictions_and_defenses}

    for known in extraction.known_from_profile:
        if known.source_layer == "life_nuances":
            nuance = nuances.get(known.source_id)
            facts.append(
                ProfileFactInPlay(
                    layer="life_nuances",
                    id=known.source_id,
                    headline=known.fact,
                    detail=(
                        "бессрочный факт"
                        if nuance and nuance.expires_at is None
                        else (f"актуально до {nuance.expires_at.date().isoformat()}" if nuance else None)
                    ),
                    weight=f"вес {nuance.impact_weight}" if nuance else None,
                    why_it_matters=known.why_used,
                    stale=known.stale,
                )
            )
            if not known.stale:
                constraints.append(
                    ConstraintEntry(
                        parameter=CATEGORY_PARAMETER.get(known.category or "", known.category or "Факт профиля"),
                        parameter_id=f"profile_{known.source_id}",
                        answers=[known.fact],
                        source="profile",
                        signal_source="PROFILE_RECORD",
                        answered=True,
                        note=f"взято из профиля ({known.source_id}), пользователь не переспрашивается",
                    )
                )
        elif known.source_layer == "traits_and_cognitive":
            trait = traits.get(known.source_id)
            facts.append(
                ProfileFactInPlay(
                    layer="traits_and_cognitive",
                    id=known.source_id,
                    headline=known.fact,
                    detail=f"confidence {trait.confidence:.2f}" if trait else None,
                    weight=None,
                    why_it_matters=known.why_used,
                )
            )
        elif known.source_layer == "contradictions_and_defenses":
            item = contradictions.get(known.source_id)
            facts.append(
                ProfileFactInPlay(
                    layer="contradictions_and_defenses",
                    id=known.source_id,
                    headline=known.fact,
                    detail=item.observed_pattern if item else None,
                    weight=None,
                    why_it_matters=known.why_used,
                )
            )

    facts.extend(_relevant_blind_spots(profile, query, extraction))
    return facts, constraints


def _query_constraints(raw_query: str, extraction: InitialExtraction) -> list[ConstraintEntry]:
    """Факты, сказанные прямо в запросе: жёсткая рамка, а не гипотезы для роя."""
    texts: list[str] = []
    for fact in extraction.explicit_facts:
        clean = fact.strip()
        if len(clean) < 8 or not FACTUAL_MARKER_RE.search(clean):
            continue
        if all(_stems(clean) != _stems(existing) for existing in texts):
            texts.append(clean[:300])
    for parameter, sentence in structural_detector.detect_query_facts(raw_query):
        if any(len(_stems(sentence) & _stems(existing)) >= 3 for existing in texts):
            continue
        texts.append(sentence)

    result: list[ConstraintEntry] = []
    for index, sentence in enumerate(texts[:6]):
        parameter = next(
            (name for name, pattern in structural_detector.QUERY_FACT_RULES if pattern.search(sentence)),
            "Факт запроса",
        )
        result.append(
            ConstraintEntry(
                parameter=parameter,
                parameter_id=f"query_{index + 1}",
                answers=[sentence],
                source="query",
                signal_source="VERBATIM_USER_FACT",
                answered=True,
                note="сказано прямо в запросе: это рамка реальности, а не гипотеза",
            )
        )
    return result


def _selected_profile_fact_ids(schema: CalibrationSchema, answers: CalibrationAnswers) -> set[str]:
    """Профильные факты, которые пользователь заменил своим чипсом: чипс сильнее записи профиля."""
    if answers.skipped:
        return set()
    return {
        group.profile_fact_id
        for group in schema.chip_groups
        if group.profile_fact_id and answers.selected_chips.get(group.id)
    }


def _hint_constraints(
    schema: CalibrationSchema, profile: UserProfile, answers: CalibrationAnswers
) -> list[ConstraintEntry]:
    """Факты профиля, которые калибровка предлагает подтвердить: не теряем их, если чипс не нажали."""
    nuances = {item.id: item for item in profile.life_nuances}
    replaced = _selected_profile_fact_ids(schema, answers)
    result: list[ConstraintEntry] = []
    for group in schema.chip_groups:
        if group.profile_fact_id in replaced:
            continue
        nuance = nuances.get(group.profile_fact_id or "")
        if nuance is None or not nuance.is_current():
            continue
        result.append(
            ConstraintEntry(
                parameter=group.parameter,
                parameter_id=f"profile_{nuance.id}",
                chip_group_id=group.id,
                chip_group_label=group.parameter,
                answers=[nuance.fact],
                source="profile",
                signal_source="PROFILE_RECORD",
                answered=True,
                note=f"предложено к подтверждению чипсом ({group.id}); взято из профиля ({nuance.id})",
            )
        )
    return result


def _calibration_constraints(
    schema: CalibrationSchema, answers: CalibrationAnswers
) -> tuple[list[ConstraintEntry], list[str], list[str]]:
    """Возвращает (подтверждённые параметры, параметры без ответа, человеческие ярлыки без ответа)."""
    constraints: list[ConstraintEntry] = []
    unanswered: list[str] = []
    unanswered_labels: list[str] = []

    for group in schema.chip_groups:
        chosen = answers.selected_chips.get(group.id, []) if not answers.skipped else []
        label_map = {o.id: o.label for o in group.options}
        labels = [label_map[oid] for oid in chosen if oid in label_map]

        if labels:
            constraints.append(
                ConstraintEntry(
                    parameter=group.parameter,
                    parameter_id=group.id,
                    chip_group_id=group.id,
                    chip_group_label=group.parameter,
                    answers=labels,
                    source="calibration",
                    signal_source="APPROXIMATE_UI_CHIP",
                    answered=True,
                )
            )
        elif group.profile_fact_id and not answers.skipped:
            # чипс предложен на подтверждение профиля: молчание не делает известный факт «неизвестностью»
            continue
        else:
            unanswered.append(group.id)
            unanswered_labels.append(group.parameter)
            constraints.append(
                ConstraintEntry(
                    parameter=group.parameter,
                    parameter_id=group.id,
                    chip_group_id=group.id,
                    chip_group_label=group.parameter,
                    answers=[],
                    source="calibration",
                    signal_source="APPROXIMATE_UI_CHIP",
                    answered=False,
                    status="not_provided",
                    note=(
                        "NOT_PROVIDED_BY_USER: калибровка пропущена целиком — значение неизвестно, это не ноль"
                        if answers.skipped
                        else "NOT_PROVIDED_BY_USER: параметр не выбран — значение неизвестно, это не ноль"
                    ),
                )
            )

    return constraints, unanswered, unanswered_labels


def _open_answers(
    schema: CalibrationSchema, answers: CalibrationAnswers
) -> list[OpenAnswerRead]:
    result: list[OpenAnswerRead] = []
    for question in schema.optional_questions:
        raw = None if answers.skipped else answers.optional_answers.get(question.id)
        answer = raw.strip() if raw else None
        if answer:
            read = "Ответ зафиксирован дословно. Это первичный материал для зонда, интерпретация — на следующем этапе."
        elif answers.skipped:
            read = "Калибровка пропущена целиком — зонд не сработал, слепая зона остаётся непроверенной."
        else:
            read = "Вопрос оставлен пустым. Тишина на прямой зонд — тоже сигнал, его нельзя записывать как «нет проблемы»."
        result.append(
            OpenAnswerRead(
                question_id=question.id,
                question=question.question,
                answer=answer,
                probes=question.why_this_stings,
                read=read,
                signal_source="VERBATIM_USER_FACT",
            )
        )
    return result


def _not_provided(schema: CalibrationSchema, answers: CalibrationAnswers) -> list[NotProvidedField]:
    """Пропуски в явном виде: каждый невыбранный чипс и каждый пустой открытый вопрос.

    Молча выкинуть параметр нельзя: следующий агент обязан увидеть, что это неизвестность,
    а не «подушки нет» / «срока нет».
    """
    items: list[NotProvidedField] = []
    for group in schema.chip_groups:
        chosen = [] if answers.skipped else answers.selected_chips.get(group.id, [])
        if chosen:
            continue
        if group.profile_fact_id and not answers.skipped:
            # факт уже в профиле, чипс был предложен на подтверждение — это не белое пятно
            continue
        items.append(
            NotProvidedField(
                field=group.id,
                parameter=group.parameter,
                kind="calibration_chip",
            )
        )
    for question in schema.optional_questions:
        raw = None if answers.skipped else answers.optional_answers.get(question.id)
        if raw and raw.strip():
            continue
        items.append(
            NotProvidedField(
                field=question.id,
                parameter=question.question,
                kind="open_question",
                meaning=(
                    "Открытый вопрос оставлен без ответа. Слепая зона не проверена: "
                    "НЕ считать, что проблемы нет или что ответ отрицательный."
                ),
            )
        )
    return items


def _completeness(
    extraction: InitialExtraction,
    constraints: list[ConstraintEntry],
    skipped: bool,
) -> Completeness:
    answered_groups = {
        c.parameter_id for c in constraints if c.source == "calibration" and c.answered
    }

    total = 0
    covered = 0
    missing: list[str] = []
    for gap in extraction.context_gaps:
        weight = IMPACT_WEIGHT.get(gap.impact, 1)
        total += weight
        is_covered = gap.covered_by_profile or gap.id in answered_groups
        if is_covered:
            covered += weight
        else:
            missing.append(gap.gap)

    score = round(100 * covered / total) if total else 0
    level = "high" if score >= 75 else "medium" if score >= 45 else "low"

    profile_anchor = len([c for c in constraints if c.source == "profile"])
    if skipped:
        summary = (
            f"Калибровка пропущена: ни один из параметров реальности не подтверждён ({score}%). "
            f"Опорой остаются только запрос и профиль ({profile_anchor} актуальных фактов). "
            f"Без ответов остались: {', '.join(missing) if missing else '—'}. "
            "Следующий этап обязан работать с ними как с неизвестными, а не как с допущениями по умолчанию."
        )
    elif score >= 75:
        summary = f"Контекст закрыт на {score}%. Ключевые параметры реальности подтверждены пользователем, можно передавать дальше."
    elif score >= 45:
        summary = f"Контекст закрыт на {score}%. Часть критичных вводных всё ещё неизвестна: {', '.join(missing) if missing else '—'}."
    else:
        summary = f"Контекст закрыт на {score}%. Собрана рамка ситуации, но решать на этих данных нельзя: {', '.join(missing) if missing else '—'}."

    return Completeness(score=score, level=level, skipped=skipped, summary=summary)


def _situation_framing(
    extraction: InitialExtraction,
    constraints: list[ConstraintEntry],
    skipped: bool,
) -> str:
    parts = [
        extraction.situation_oneline,
        f"Ставки: {extraction.stakes_guess}",
    ]
    calibration = [c for c in constraints if c.source == "calibration" and c.answered]
    if calibration:
        confirmed = "; ".join(f"{c.parameter} — {', '.join(c.answers)}" for c in calibration)
        parts.append(f"Подтверждено пользователем: {confirmed}.")
    elif skipped:
        parts.append("Калибровка пропущена: параметры реальности не подтверждены, их нельзя считать известными.")
    else:
        parts.append("Параметры реальности не подтверждены: пользователь не выбрал ни одного чипа.")

    not_provided_labels = [
        c.parameter for c in constraints if c.source == "calibration" and not c.answered
    ]
    if not_provided_labels:
        parts.append(
            "Неизвестно (NOT_PROVIDED_BY_USER, не ноль): "
            + ", ".join(not_provided_labels)
            + "."
        )

    profile_facts = [c for c in constraints if c.source == "profile"]
    if profile_facts:
        parts.append(
            "Из профиля подтянуто без переспрашивания: "
            + "; ".join(f"{c.parameter} — {c.answers[0]}" for c in profile_facts[:3])
            + "."
        )
    return " ".join(p.rstrip() for p in parts)


def _handoff_notes(
    extraction: InitialExtraction,
    constraints: list[ConstraintEntry],
    open_answers: list[OpenAnswerRead],
    profile_facts: list[ProfileFactInPlay],
    skipped: bool,
    not_provided: list[NotProvidedField],
    admissions: list | None = None,
    anomalies: list | None = None,
) -> list[str]:
    notes: list[str] = []
    missing = [
        c.parameter for c in constraints if c.source == "calibration" and not c.answered
    ]

    if not_provided:
        notes.append(
            "NOT_PROVIDED_BY_USER (неизвестность, не ноль): "
            + "; ".join(f"{item.parameter} [{item.field}]" for item in not_provided)
            + ". Эти значения нельзя превращать в утвердительные негативные факты "
            "и нельзя достраивать за пользователя — только проверять зондом."
        )

    if skipped:
        notes.append(
            "Калибровка пропущена пользователем. Не считать известными: "
            + (", ".join(missing) if missing else "параметры реальности")
            + "."
        )
    elif missing:
        notes.append(
            "Без ответа остались параметры: " + ", ".join(missing) + ". Любое решение, опирающееся на них, — допущение."
        )

    stale = [f for f in profile_facts if f.stale]
    if stale:
        notes.append(
            "Истёкшие факты профиля ("
            + ", ".join(f.id for f in stale)
            + ") использовать нельзя: перепроверить в начале следующего этапа."
        )

    contradicted = [c for c in extraction.contradictions]
    if contradicted:
        notes.append(
            "Учитывать расхождения профиля: "
            + ", ".join(c.profile_ref.split(".")[-1] for c in contradicted)
            + ". Предложения, которые их игнорируют, будут отвергнуты пользователем."
        )

    if extraction.urgency == "low":
        notes.append("Срок не задан: первым шагом следующего этапа должно быть назначение дедлайна, иначе решение не проверяемо.")

    if any(a.answer for a in open_answers):
        notes.append("Открытые ответы пользователя важнее чипсов: при конфликте данных приоритет у дословного текста.")
    elif not skipped:
        notes.append("Ни один открытый зонд не заполнен: слепые зоны не проверены, не выдавать их за факты.")

    if admissions:
        notes.append(
            "АНТИ-ПОПУГАЙ: пользователь уже сам назвал (" + "; ".join(a.thesis[:120] for a in admissions[:3]) + "). "
            "Это не открытие и не гипотеза: повторять его как инсайт запрещено, спрашивать надо глубже."
        )

    if anomalies:
        notes.append(
            "СТРУКТУРНЫЕ АНОМАЛИИ (" + "; ".join(a.anomaly[:140] for a in anomalies[:3]) + "). "
            "Запрос может быть ложным фасадом: первый срез роя обязан атаковать именно это, а не пересказывать факты."
        )

    notes.append("Этот этап собирает контекст. Он не содержит выводов, вариантов и рекомендаций.")
    return notes


def assemble(
    *,
    raw_query: str,
    extraction: InitialExtraction,
    schema: CalibrationSchema,
    answers: CalibrationAnswers,
    profile: UserProfile,
    now: datetime | None = None,
) -> FinalContextPayload:
    now = now or utc_now()
    validate_answers(schema, answers)

    calibration_constraints, unanswered_ids, _ = _calibration_constraints(schema, answers)
    profile_facts, profile_constraints = _profile_facts(profile, extraction, raw_query)
    replaced_profile_ids = _selected_profile_fact_ids(schema, answers)
    if replaced_profile_ids:
        profile_constraints = [
            item for item in profile_constraints if item.parameter_id not in {f"profile_{pid}" for pid in replaced_profile_ids}
        ]
    hint_constraints = _hint_constraints(schema, profile, answers)
    known_profile_ids = {item.parameter_id for item in profile_constraints}
    hint_constraints = [item for item in hint_constraints if item.parameter_id not in known_profile_ids]
    constraints = (
        _query_constraints(raw_query, extraction)
        + calibration_constraints
        + profile_constraints
        + hint_constraints
    )
    verified_constraints = [item for item in constraints if item.answered]
    open_answers = _open_answers(schema, answers)
    not_provided = _not_provided(schema, answers)

    # Уже названное вслух и структурные аномалии: модель + правила, чтобы не потерять неудобное.
    open_text = " ".join(item.answer for item in open_answers if item.answer)
    factual_text = " ".join(
        f"{item.parameter} {' '.join(item.answers)}" for item in verified_constraints if item.answers
    )
    admissions = structural_detector.merge_admissions(
        extraction.self_reported_admissions,
        structural_detector.detect_admissions(open_text, source="query") if open_text else [],
    )
    detected_anomalies = structural_detector.detect_anomalies(
        raw_query,
        extra_text=f"{factual_text} {open_text}",
        domain=extraction.domain,
        stuck_note=extraction.stuck_type_note,
    )
    anomalies = structural_detector.merge_anomalies(extraction.structural_anomalies, detected_anomalies)

    remaining = [
        gap.gap
        for gap in extraction.context_gaps
        if not gap.covered_by_profile and gap.id in unanswered_ids
    ]

    return FinalContextPayload(
        situation_framing=_situation_framing(extraction, constraints, answers.skipped),
        domain=extraction.domain,
        domain_tags=extraction.domain_tags,
        stuck_type=extraction.stuck_type,
        urgency=extraction.urgency,
        confirmed_constraints=constraints,
        verified_constraints=verified_constraints,
        self_reported_admissions=admissions,
        structural_anomalies=anomalies,
        profile_facts_in_play=profile_facts,
        linguistic_flags=extraction.linguistic_markers,
        contradictions_in_play=list(extraction.contradictions),
        open_answers=open_answers,
        not_provided=not_provided,
        remaining_unknowns=remaining,
        completeness=_completeness(extraction, constraints, answers.skipped),
        handoff_notes=_handoff_notes(
            extraction,
            constraints,
            open_answers,
            profile_facts,
            answers.skipped,
            not_provided,
            admissions=admissions,
            anomalies=anomalies,
        ),
    )
