"""Сборка промптов Агента 1 из markdown-файла + JSON Schema контракта."""

from __future__ import annotations

import json
from datetime import datetime

from .. import config
from ..schemas import (
    Agent1Output,
    Agent2Output,
    Agent3ProbeOutput,
    Agent3VerdictsOutput,
    FinalContextPayload,
    Probe,
    ProbeStep,
    SwarmHypothesis,
    UserProfile,
)
from ..store import profile_as_prompt_json


def agent1_system_prompt() -> str:
    if not config.AGENT1_PROMPT_FILE.exists():
        raise FileNotFoundError(f"agent prompt not found: {config.AGENT1_PROMPT_FILE}")
    base = config.AGENT1_PROMPT_FILE.read_text(encoding="utf-8").strip()
    schema = json.dumps(Agent1Output.model_json_schema(), ensure_ascii=False)
    return (
        f"{base}\n\n"
        "## JSON SCHEMA (verbatim)\n\n"
        "Ответ обязан валидироваться этой схемой. Она приоритетнее текстового описания.\n"
        f"```json\n{schema}\n```\n"
    )


def agent1_user_prompt(query: str, profile: UserProfile, today: datetime | None = None) -> str:
    today = today or datetime.now()
    safe_query = query.replace('"""', "«»").strip()
    return (
        "## ЗАПРОС ПОЛЬЗОВАТЕЛЯ\n"
        '"""\n'
        f"{safe_query}\n"
        '"""\n\n'
        "## ПРОФИЛЬ ПОЛЬЗОВАТЕЛЯ (JSON)\n"
        f"{profile_as_prompt_json(profile)}\n\n"
        "## ДАТА\n"
        f"{today.date().isoformat()}\n\n"
        "## НАПОМИНАНИЕ\n"
        "Профиль — не украшение: сверь запрос с ним до того, как формулировать пробелы. "
        "Не спрашивай того, что уже известно и актуально. Истёкшие факты помечай stale и перепроверяй. "
        "Верни только JSON по схеме."
    )


# ─────────────────────────────────────────────────────────────────────────────
# Итерация 2: Агент 2 (рой) и Агент 3 (зонды)
# ─────────────────────────────────────────────────────────────────────────────


def _read_prompt(path, label: str) -> str:
    if not path.exists():
        raise FileNotFoundError(f"{label} prompt not found: {path}")
    return path.read_text(encoding="utf-8").strip()


def _with_schema(base: str, schema: dict, title: str = "JSON SCHEMA (verbatim)") -> str:
    return (
        f"{base}\n\n"
        f"## {title}\n\n"
        "Ответ обязан валидироваться этой схемой. Она приоритетнее текстового описания.\n"
        f"```json\n{json.dumps(schema, ensure_ascii=False)}\n```\n"
    )


def agent2_system_prompt() -> str:
    base = _read_prompt(config.AGENT2_PROMPT_FILE, "agent 2")
    return _with_schema(base, Agent2Output.model_json_schema())


def agent2_user_prompt(
    context: FinalContextPayload,
    profile: UserProfile,
    total_count: int,
    per_slice: int,
    today: datetime | None = None,
) -> str:
    today = today or datetime.now()
    return (
        "## ФИНАЛЬНЫЙ КОНТЕКСТ (JSON)\n"
        f"{json.dumps(context.model_dump(mode='json'), ensure_ascii=False, separators=(',', ':'))}\n\n"
        "## ПРОФИЛЬ ПОЛЬЗОВАТЕЛЯ (JSON)\n"
        f"{profile_as_prompt_json(profile)}\n\n"
        "## ПАРАМЕТРЫ РОЯ\n"
        f"total_count: {total_count}\n"
        f"per_slice: {per_slice}\n\n"
        "## ДАТА\n"
        f"{today.date().isoformat()}\n\n"
        "## НАПОМИНАНИЕ\n"
        f"Нужно ровно {total_count} гипотез: по {per_slice} на каждый из 4 срезов, без дублей и без банальностей. "
        "Атрибуция и скрытая выгода должны опираться на contradictions_and_defenses и blind_spots профиля. "
        "Верни только JSON по схеме."
    )


def agent3_system_prompt() -> str:
    base = _read_prompt(config.AGENT3_PROMPT_FILE, "agent 3")
    return _with_schema(
        base,
        {
            "probe_mode": Agent3ProbeOutput.model_json_schema(),
            "verdicts_mode": Agent3VerdictsOutput.model_json_schema(),
        },
        title="JSON SCHEMA (два режима)",
    )


def _swarm_as_prompt_json(swarm: list[SwarmHypothesis], include_eliminated: bool = False) -> str:
    payload = [
        {
            "id": h.id,
            "slice": h.slice,
            "title": h.title,
            "description": h.description,
            "weight": round(h.weight, 4),
            "status": h.status,
            "initial_priority": h.initial_priority,
            "profile_anchor": h.profile_anchor,
        }
        for h in swarm
        if include_eliminated or h.status != "eliminated"
    ]
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


def _history_as_prompt_json(history: list[ProbeStep]) -> str:
    payload = [
        {
            "step": step.step,
            "probe_type": step.probe.probe_type,
            "question": step.probe.question,
            "options": [o.label for o in step.probe.options],
            "answer_options": step.answer.option_ids,
            "answer_text": step.answer.free_text,
            "nothing_fits": step.answer.nothing_fits,
            "read": step.read,
        }
        for step in history
    ]
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


def agent3_probe_user_prompt(
    context: FinalContextPayload,
    swarm: list[SwarmHypothesis],
    history: list[ProbeStep],
    step: int,
    min_probes: int,
    max_probes: int,
) -> str:
    living = [h for h in swarm if h.status == "active"]
    return (
        "## РЕЖИМ\n\nprobe\n\n"
        "## ФИНАЛЬНЫЙ КОНТЕКСТ (JSON)\n"
        f"{json.dumps(context.model_dump(mode='json'), ensure_ascii=False, separators=(',', ':'))}\n\n"
        "## АКТИВНЫЕ ГИПОТЕЗЫ (JSON)\n"
        f"{_swarm_as_prompt_json(living)}\n\n"
        "## ИСТОРИЯ ЗОНДОВ (JSON)\n"
        f"{_history_as_prompt_json(history)}\n\n"
        "## ГРАНИЦЫ ЦИКЛА\n"
        f"step: {step}\n"
        f"min_probes: {min_probes}\n"
        f"max_probes: {max_probes}\n\n"
        "## НАПОМИНАНИЕ\n"
        "Твой зонд должен расколоть массу верхних гипотез, а не хвоста. "
        "Если активных много и они близки по весу — провокационные карточки на 3–4 разных механизма. "
        "Если верх очевиден — дерзкая развилка прямой проверки (direct_fork). "
        "Не повторяй вопросы из истории. Открытые вопросы запрещены. Верни только JSON по схеме режима probe."
    )


def agent3_verdicts_user_prompt(
    context: FinalContextPayload,
    probe: Probe,
    answer: dict,
    swarm: list[SwarmHypothesis],
) -> str:
    living = [h for h in swarm if h.status == "active"]
    return (
        "## РЕЖИМ\n\nverdicts\n\n"
        "## ЗОНД (JSON)\n"
        f"{json.dumps(probe.model_dump(mode='json'), ensure_ascii=False, separators=(',', ':'))}\n\n"
        "## ОТВЕТ ПОЛЬЗОВАТЕЛЯ (JSON)\n"
        f"{json.dumps(answer, ensure_ascii=False, separators=(',', ':'))}\n\n"
        "## АКТИВНЫЕ ГИПОТЕЗЫ (JSON)\n"
        f"{_swarm_as_prompt_json(living)}\n\n"
        "## ФИНАЛЬНЫЙ КОНТЕКСТ (JSON)\n"
        f"{json.dumps(context.model_dump(mode='json'), ensure_ascii=False, separators=(',', ':'))}\n\n"
        "## НАПОМИНАНИЕ\n"
        "Оцени только те гипотезы, которые действительно затронуты ответом, дискретными вердиктами. "
        "Дробей не считай, их посчитает бэкенд. support_hard — максимум двум гипотезам. "
        "Свободный текст читай по смыслу: что человек отрицает и что невольно подтверждает. Верни только JSON по схеме verdicts."
    )
