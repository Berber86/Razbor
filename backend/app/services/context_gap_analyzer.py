"""Агент 1 — Context_Gap_Analyzer.

Обязанности:
  * собрать промпт (роль + профиль + запрос + JSON Schema);
  * вызвать LLM строго через ``llm_client.call_structured``;
  * защитить контракт от реальной модели: не дать ей переспросить то,
    что уже известно из актуального профиля.
"""

from __future__ import annotations

import re
from datetime import datetime

from ..schemas import (
    Agent1Output,
    CalibrationSchema,
    ChipGroup,
    LLMRunInfo,
    LLMSettings,
    UserProfile,
    utc_now,
)
from . import llm_client, prompts, structural_detector

# Какие параметры калибровки считаются уже закрытыми категорией профиля.
# Если факт актуален — вопрос пользователю не задаётся (см. ТЗ, п.3.3).
CATEGORY_GUARDS: dict[str, tuple[str, ...]] = {
    "finance": ("подушк", "финансов", "резерв", "накоплен", "доход", "деньг"),
    "dependents": ("иждивен", "кто зависит", "зависит от дохода", "кто на тебе"),
    "energy": ("реальный ресурс", "энерг", "силы", "выгор"),
    "housing": ("жиль", "аренд", "ипотек"),
    "employment": ("занятост", "текущая работа", "найм"),
    "options": ("план б", "отход", "запасной"),
}


class AgentContractError(RuntimeError):
    """Модель вернула данные, которые не удалось привести к рабочему виду."""


def _now() -> datetime:
    return utc_now()


# Канон Итерации 4 (finance/relationships/health/career/obligations) → категории guard'а,
# по которым определяется, что вопрос калибровки уже закрыт профилем.
CATEGORY_GUARD_KEYS: dict[str, tuple[str, ...]] = {
    "finance": ("finance", "housing"),
    "obligations": ("dependents",),
    "health": ("energy",),
    "career": ("employment",),
    "relationships": (),
}


def _active_categories(profile: UserProfile) -> set[str]:
    """Какие вопросы калибровки уже закрыты актуальными фактами профиля.

    Категория даёт грубое покрытие, а текст факта — точное: «план Б» закрывается только
    фактом про запасной вариант, а не любым фактом из карьеры.
    """
    now = _now()
    active: set[str] = set()
    for nuance in profile.life_nuances:
        if not nuance.is_current(now):
            continue
        active.update(CATEGORY_GUARD_KEYS.get(nuance.category, ()))
        haystack = nuance.fact.lower()
        for category, guards in CATEGORY_GUARDS.items():
            if any(guard in haystack for guard in guards):
                active.add(category)
    return active


def _guard_against_profile(
    schema: CalibrationSchema, profile: UserProfile
) -> tuple[CalibrationSchema, list[str]]:
    """Убирает группы, которые дублируют актуальные факты профиля. Пол 3 группы соблюдается."""
    active = _active_categories(profile)
    if not active:
        return schema, []

    kept: list[ChipGroup] = []
    dropped: list[str] = []
    for group in schema.chip_groups:
        haystack = f"{group.parameter} {group.id}".lower()
        duplicate_of = next(
            (
                category
                for category in active
                if any(guard in haystack for guard in CATEGORY_GUARDS.get(category, ()))
            ),
            None,
        )
        if duplicate_of and len(schema.chip_groups) - len(dropped) > 3:
            dropped.append(f"{group.id} ({group.parameter}) — уже в профиле: {duplicate_of}")
            continue
        kept.append(group)

    if not dropped:
        return schema, []
    return schema.model_copy(update={"chip_groups": kept}), dropped


def _sanitize(output: Agent1Output) -> Agent1Output:
    """Мягкая уборка: реальные модели любят лишние пробелы, длинные подписи и дубли id."""
    schema = output.calibration_schema
    groups: list[ChipGroup] = []
    seen_group_ids: set[str] = set()
    for group in schema.chip_groups:
        gid = re.sub(r"[^a-z0-9_]+", "_", group.id.lower()).strip("_") or f"group_{len(groups)}"
        while gid in seen_group_ids:
            gid = f"{gid}_x"
        seen_group_ids.add(gid)

        options = []
        seen_option_ids: set[str] = set()
        for option in group.options:
            oid = re.sub(r"[^a-z0-9_]+", "_", option.id.lower()).strip("_") or f"opt_{len(options)}"
            while oid in seen_option_ids:
                oid = f"{oid}_x"
            seen_option_ids.add(oid)
            label = option.label.strip().rstrip(".!").strip()
            options.append(option.model_copy(update={"id": oid, "label": label[:40]}))

        if len(options) < 2:
            continue
        groups.append(
            group.model_copy(
                update={
                    "id": gid,
                    "parameter": group.parameter.strip()[:80],
                    "options": options,
                }
            )
        )

    if len(groups) < 3:
        raise AgentContractError(
            f"after sanitizing there are only {len(groups)} usable chip groups, contract requires 3–5"
        )

    questions = schema.optional_questions[:2]
    clean_schema = schema.model_copy(update={"chip_groups": groups[:5], "optional_questions": questions})
    return output.model_copy(update={"calibration_schema": clean_schema})


def analyze(
    query: str, profile: UserProfile, settings: LLMSettings | None = None
) -> tuple[Agent1Output, LLMRunInfo, list[str]]:
    """Возвращает (разбор, метаданные вызова, список защитных срабатываний)."""
    system_prompt = prompts.agent1_system_prompt()
    user_prompt = prompts.agent1_user_prompt(query, profile)
    json_schema = Agent1Output.model_json_schema()

    result = llm_client.call_structured(
        system_prompt=system_prompt,
        user_prompt=user_prompt,
        json_schema=json_schema,
        schema_model=Agent1Output,
        settings=settings,
    )

    output = _sanitize(Agent1Output.model_validate(result.data))
    guarded_schema, dropped = _guard_against_profile(output.calibration_schema, profile)
    output = output.model_copy(update={"calibration_schema": guarded_schema})

    # Модель могла пропустить самое неудобное: аномалии и уже названное собираем ещё и правилами.
    extraction = output.initial_extraction
    facts_text = " ".join(extraction.explicit_facts)
    detected_anomalies = structural_detector.detect_anomalies(
        query,
        extra_text=f"{facts_text} {extraction.stakes_guess}",
        domain=extraction.domain,
        stuck_note=extraction.stuck_type_note,
    )
    detected_admissions = structural_detector.detect_admissions(query, facts_text)
    extraction = extraction.model_copy(
        update={
            "structural_anomalies": structural_detector.merge_anomalies(
                extraction.structural_anomalies, detected_anomalies
            ),
            "self_reported_admissions": structural_detector.merge_admissions(
                extraction.self_reported_admissions, detected_admissions
            ),
        }
    )
    output = output.model_copy(update={"initial_extraction": extraction})

    run_info = LLMRunInfo(
        mode=result.mode,
        provider=result.provider,
        model=result.model,
        latency_ms=max(result.latency_ms, 1),
        attempts=result.attempts,
        response_format=result.response_format,
        request_id=result.request_id,
    )
    return output, run_info, dropped
