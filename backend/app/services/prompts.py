"""Сборка промптов Агента 1 из markdown-файла + JSON Schema контракта."""

from __future__ import annotations

import json
import re
from datetime import datetime

from .. import config, store
from ..schemas import (
    DOSSIER_BLOCK_IDS,
    Agent1Output,
    Agent2Output,
    Agent3ProbeOutput,
    Agent3VerdictsOutput,
    Agent4CrossExamOutput,
    Agent4DeepDiveOutput,
    Agent4DossierOutput,
    DiagnosisSummary,
    Dossier,
    DossierBlock,
    FinalContextPayload,
    MemoryPatch,
    MissRecoveryOutput,
    ParadoxFunnel,
    ParadoxRound,
    Probe,
    ProbeStep,
    StrategyArchitectOutput,
    StrategySpace,
    SwarmHypothesis,
    UserProfile,
)
from ..store import serialize_full_profile_for_llm
from . import dossier_plan, risk_boundary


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
    stale = store.stale_facts_payload(profile, today)
    return (
        "## ЗАПРОС ПОЛЬЗОВАТЕЛЯ\n"
        '"""\n'
        f"{safe_query}\n"
        '"""\n\n'
        "## УСТАРЕВШИЕ ФАКТЫ (ТРЕБУЮТ ПЕРЕПРОВЕРКИ ПРИ РЕЛЕВАНТНОСТИ)\n"
        f"{stale}\n\n"
        "## ПРОФИЛЬ ПОЛЬЗОВАТЕЛЯ (JSON)\n"
        f"{serialize_full_profile_for_llm(profile)}\n\n"
        "## ДАТА\n"
        f"{today.date().isoformat()}\n\n"
        "## НАПОМИНАНИЕ\n"
        "Профиль — не украшение: сверь запрос с ним до того, как формулировать пробелы. "
        "Не спрашивай того, что уже известно и актуально. Устаревшие факты (expires_at в прошлом) — "
        "не текущая реальность: помечай их stale и перепроверяй, если они релевантны запросу. "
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


SIGNAL_SOURCE_RULE = (
    "APPROXIMATE_UI_CHIP — это огрублённый тег из готовых вариантов, а не прямая речь. "
    "VERBATIM_USER_FACT — слова самого пользователя (запрос, открытый ответ, свободный текст в зонде). "
    "Если VERBATIM_USER_FACT расходится с ранее выбранным APPROXIMATE_UI_CHIP, это refinement грубого тега: "
    "не ложь, не занижение собственных достижений и не психологическое противоречие. "
    "В выводе используй уточнённый факт; на чипсе нельзя строить обвинение в самообмане."
)


def signal_sources_payload(context: FinalContextPayload, history: list[ProbeStep] | None = None) -> str:
    """Явная маркировка источника каждого факта: чипс калибровки vs дословные слова пользователя."""
    chips = [
        {
            "chip_group_id": c.chip_group_id,
            "chip_group_label": c.chip_group_label,
            "parameter": c.parameter,
            "answer": c.answers,
            "source": "APPROXIMATE_UI_CHIP",
        }
        for c in context.confirmed_constraints
        if c.source == "calibration" and c.answered
    ]
    profile_records = [
        {
            "chip_group_id": c.chip_group_id,
            "chip_group_label": c.chip_group_label,
            "parameter": c.parameter,
            "answer": c.answers,
            "source": "PROFILE_RECORD",
        }
        for c in context.confirmed_constraints
        if c.source == "profile" and c.answered
    ]
    verbatim: list[dict] = [
        {
            "kind": "open_answer",
            "question": item.question,
            "text": item.answer,
            "source": "VERBATIM_USER_FACT",
        }
        for item in context.open_answers
        if item.answer
    ]
    # Твёрдые факты, вскрытые свободным текстом воронки парадоксов: тот же приоритет, что у зондов.
    for entry in context.verified_constraints:
        if entry.signal_source == "VERBATIM_USER_FACT" and entry.answers:
            verbatim.append(
                {
                    "kind": "paradox_free_text",
                    "parameter": entry.parameter,
                    "text": " ".join(entry.answers).strip(),
                    "source": "VERBATIM_USER_FACT",
                }
            )
    for step in history or []:
        if step.answer.free_text.strip():
            verbatim.append(
                {
                    "kind": "probe_free_text",
                    "step": step.step,
                    "text": step.answer.free_text.strip(),
                    "source": "VERBATIM_USER_FACT",
                }
            )
    numbered = [item for item in verbatim if re.search(r"\d", str(item.get("text") or ""))]
    payload = {
        "approximate_ui_chips": chips,
        "verbatim_user_facts": verbatim,
        "profile_records": profile_records,
        # расхождение чипса и чисел в свободном тексте — уточнение интерфейса, не свойство человека
        "verbatim_with_numbers": numbered,
        "chip_refinement_signal": bool(chips) and bool(numbered),
    }
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


def agent2_system_prompt() -> str:
    base = _read_prompt(config.AGENT2_PROMPT_FILE, "agent 2")
    return _with_schema(base, Agent2Output.model_json_schema())


def not_provided_payload(context: FinalContextPayload) -> str:
    """Явный блок пропусков: агенты обязаны видеть их как неизвестность, а не как ноль."""
    if not context.not_provided:
        return "[]  # пропусков нет: все параметры калибровки и открытые вопросы заполнены"
    return json.dumps(
        [item.model_dump(mode="json") for item in context.not_provided],
        ensure_ascii=False,
        separators=(",", ":"),
    )


def verified_frame_payload(context: FinalContextPayload) -> str:
    """Жёсткая рамка реальности: 100%-факты, которые в рой не попадают."""
    frame = [
        {
            "chip_group_id": entry.chip_group_id,
            "chip_group_label": entry.chip_group_label,
            "parameter": entry.parameter,
            "fact": entry.answers,
            "source": entry.source,
            "signal_source": entry.signal_source,
        }
        for entry in context.verified_constraints
    ]
    if not frame:
        return "[]  # подтверждённых фактов нет: рамка пуста, но и выдумывать её нельзя"
    return json.dumps(frame, ensure_ascii=False, separators=(",", ":"))


def admissions_payload(context: FinalContextPayload) -> str:
    if not context.self_reported_admissions:
        return "[]  # пользователь ничего не признал вслух: правило анти-попугая не срабатывает"
    return json.dumps(
        [item.model_dump(mode="json") for item in context.self_reported_admissions],
        ensure_ascii=False,
        separators=(",", ":"),
    )


def anomalies_payload(context: FinalContextPayload) -> str:
    if not context.structural_anomalies:
        return "[]  # аномалий не найдено: тогда первый срез проверяет саму рамку запроса"
    return json.dumps(
        [item.model_dump(mode="json") for item in context.structural_anomalies],
        ensure_ascii=False,
        separators=(",", ":"),
    )


def resolved_anomalies_payload(context: FinalContextPayload) -> str:
    """Закрытые в парадоксах аномалии — установленные факты, а не неизвестность."""
    if not context.resolved_anomalies:
        return "[]  # закрытых аномалий нет: открытые пробелы ещё нужно проверять"
    return json.dumps(
        [item.model_dump(mode="json") for item in context.resolved_anomalies],
        ensure_ascii=False,
        separators=(",", ":"),
    )


def truths_payload(context: FinalContextPayload) -> str:
    if not context.synthesized_truths:
        return "[]  # воронка парадоксов не дала вскрытых истин: работай с аномалиями и рамкой"
    return json.dumps(context.synthesized_truths, ensure_ascii=False, separators=(",", ":"))


def paradox_funnel_payload(funnel: ParadoxFunnel | None) -> str:
    """Полная воронка парадоксов: вопросы, чипсы и дословные ответы как доказательная база.

    Чипс остаётся ``APPROXIMATE_UI_CHIP``, свободный текст — ``VERBATIM_USER_FACT``:
    агенты ниже по конвейеру не имеют права путать эти два источника.
    """
    if funnel is None:
        return "null  # воронка парадоксов не запускалась: опирайся на рамку и аномалии"
    rounds = []
    for round_item in funnel.rounds:
        rounds.append(
            {
                "round": round_item.round_number,
                "title": round_item.title,
                "paradoxes": [
                    {
                        "id": item.id,
                        "title": item.title,
                        "question": item.question,
                        "selected_options": item.selected_options,
                        "free_text": item.free_text,
                        "source": {
                            "selected": item.selected_signal_source,
                            "free_text": item.free_text_signal_source if item.free_text else None,
                        },
                    }
                    for item in round_item.paradoxes
                ],
            }
        )
    payload = {
        "status": funnel.status,
        "current_round": funnel.current_round,
        "synthesized_truths": funnel.synthesized_truths,
        "rounds": rounds,
    }
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


def _paradox_history_payload(history: list[ParadoxRound]) -> str:
    if not history:
        return "[]  # это первый раунд: истории ещё нет"
    return json.dumps(
        [item.model_dump(mode="json") for item in history],
        ensure_ascii=False,
        separators=(",", ":"),
    )


def _paradox_common(context: FinalContextPayload, profile: UserProfile) -> str:
    return (
        "## ФИНАЛЬНЫЙ КОНТЕКСТ (JSON)\n"
        f"{json.dumps(context.model_dump(mode='json'), ensure_ascii=False, separators=(',', ':'))}\n\n"
        "## РАМКА РЕАЛЬНОСТИ (verified_constraints, 100% ФАКТЫ — НЕ ГИПОТЕЗЫ И НЕ ПАРАДОКСЫ)\n"
        f"{verified_frame_payload(context)}\n\n"
        "## УЖЕ НАЗВАНО ПОЛЬЗОВАТЕЛЕМ (self_reported_admissions) — АНТИ-ПОПУГАЙ\n"
        "Эти тезисы человек произнёс сам. Парадоксом может быть только то, что за ними не объяснено.\n"
        f"{admissions_payload(context)}\n\n"
        "## СТРУКТУРНЫЕ АНОМАЛИИ (structural_anomalies) — ГЛАВНОЕ ТОПЛИВО\n"
        f"{anomalies_payload(context)}\n\n"
        "## ПРОФИЛЬ ПОЛЬЗОВАТЕЛЯ (JSON)\n"
        f"{serialize_full_profile_for_llm(profile)}\n\n"
    )


def paradox_round_user_prompt(
    context: FinalContextPayload,
    profile: UserProfile,
    round_number: int,
    history: list[ParadoxRound],
    today: datetime | None = None,
) -> str:
    today = today or datetime.now()
    return (
        "## РЕЖИМ: paradox_round\n\n"
        f"## НОМЕР РАУНДА: {round_number}\n\n"
        f"{_paradox_common(context, profile)}"
        "## ИСТОРИЯ ПАРАДОКСОВ (JSON): вопросы, варианты и ответы предыдущих раундов\n"
        f"{_paradox_history_payload(history)}\n\n"
        "## ДАТА\n"
        f"{today.date().isoformat()}\n\n"
        "## НАПОМИНАНИЕ\n"
        "Раунд 1 — ровно 3 парадокса, в каждом ровно 5 конкретных механизмов. "
        "Раунд 2 — ровно 2 парадокса по 4 варианта; если в свободном тексте Раунда 1 появился новый след, "
        "первый парадокс обязан схватить именно его. Раунд 3 — ровно 1 парадокс с 3 вариантами про корневой нерв. "
        "Запрещено повторять вопросы и варианты прошлых раундов. Запрещено пересказывать уже названное "
        "пользователем как парадокс. Варианты — жизненные механизмы (деньги, жильё, работа, помощь, долг, роль, срок), "
        "а не абстрактная психология. Верни только JSON по схеме."
    )


def paradox_synthesis_user_prompt(
    context: FinalContextPayload,
    profile: UserProfile,
    history: list[ParadoxRound],
    skipped: bool,
    today: datetime | None = None,
) -> str:
    today = today or datetime.now()
    return (
        "## РЕЖИМ: paradox_synthesis\n\n"
        f"{_paradox_common(context, profile)}"
        "## ИСТОРИЯ ПАРАДОКСОВ (JSON): все ответы пользователя\n"
        f"{_paradox_history_payload(history)}\n\n"
        f"## ДОСРОЧНЫЙ ВЫХОД: {'true' if skipped else 'false'}\n\n"
        "## ДАТА\n"
        f"{today.date().isoformat()}\n\n"
        "## НАПОМИНАНИЕ\n"
        "Собери 3–5 вскрытых объяснений реальности: что происходит и почему это держит ситуацию. "
        "Свободный текст пользователя сильнее чекбокса: чекбокс — огрублённый механизм, текст — дословный факт. "
        "Не выдумывай цифры и не пересказывай то, что человек уже сказал о себе как открытие. "
        "В new_verified_constraints попадают только новые твёрдые факты из свободного текста; если их нет — пустой массив.\n"
        "ОБЯЗАТЕЛЬНО раздели исходные structural_anomalies по ответам всех раундов: "
        "`resolved_anomalies` — только те, которым пользователь дал фактическое объяснение "
        "(`{anomaly_id, resolved_fact}`; id строго из входа, resolved_fact — его словами); "
        "`new_open_anomalies` — новые нестыковки, всплывшие в ответах. Аномалии без объяснения "
        "в оба списка НЕ добавляй: бэкенд оставит их открытыми. Если объяснений нет — пустые массивы. "
        "Нельзя закрывать аномалию догадкой или чекбоксом без факта. "
        "Верни только JSON по схеме."
    )


def agent2_user_prompt(
    context: FinalContextPayload,
    profile: UserProfile,
    total_count: int,
    per_slice: int | None = None,
    funnel: ParadoxFunnel | None = None,
    today: datetime | None = None,
    repair_notes: list[str] | None = None,
) -> str:
    # ``per_slice`` оставлен только для чтения старых вызовов: квоты по категориям больше нет
    # и в промпт она не попадает.
    _ = per_slice
    today = today or datetime.now()
    repair_block = ""
    if repair_notes:
        repair_block = (
            "## ЗАМЕЧАНИЯ К ПРЕДЫДУЩЕМУ РОЮ (исправь, не повторяй ошибку)\n"
            + "\n".join(f"- {note}" for note in repair_notes[:6])
            + "\n\n"
        )
    return (
        "## ФИНАЛЬНЫЙ КОНТЕКСТ (JSON)\n"
        f"{json.dumps(context.model_dump(mode='json'), ensure_ascii=False, separators=(',', ':'))}\n\n"
        "## РАМКА РЕАЛЬНОСТИ (verified_constraints, 100% ФАКТЫ — НЕ ГИПОТЕЗЫ)\n"
        "Пересказывать эти факты как гипотезы запрещено: они уже установлены и не проверяются роем.\n"
        f"{verified_frame_payload(context)}\n\n"
        "## УЖЕ НАЗВАНО ПОЛЬЗОВАТЕЛЕМ (self_reported_admissions) — АНТИ-ПОПУГАЙ\n"
        "Эти тезисы человек произнёс сам. Гипотезой-открытием они быть не могут: спрашивай глубже.\n"
        f"{admissions_payload(context)}\n\n"
        "## СТРУКТУРНЫЕ АНОМАЛИИ (structural_anomalies) — ТОЛЬКО ОТКРЫТЫЕ ПРОБЕЛЫ\n"
        "Если в рое есть гипотеза root_reframing, хотя бы одна такая версия обязана атаковать эти аномалии.\n"
        f"{anomalies_payload(context)}\n\n"
        "## RESOLVED_IN_PARADOXES (УЖЕ УСТАНОВЛЕННЫЕ ФАКТЫ)\n"
        "ЗАПРЕЩЕНО генерировать гипотезы о том, что данные из `RESOLVED_IN_PARADOXES` якобы \"не названы\", "
        "\"скрыты\" или \"неизвестны\". Это уже установленные факты реальности: их можно только "
        "использовать как опору и копать на этаж глубже — что этот факт защищает и почему выход из него "
        "ощущается как потеря.\n"
        f"{resolved_anomalies_payload(context)}\n\n"
        "## ВСКРЫТЫЕ ИСТИНЫ ВОРОНКИ ПАРАДОКСОВ (synthesized_truths)\n"
        "Это установленные объяснения из ответов пользователя, а не гипотезы: они задают, какой узел "
        "рой обязан раскапывать глубже, а не пересказывать обратно. Запрещено тратить слоты роя на "
        "пересказ synthesized_truths и resolved_anomalies: рой — следующий уровень причин, а не эхо Парадоксов.\n"
        f"{truths_payload(context)}\n\n"
        "## ВОРОНКА ПАРАДОКСОВ ЦЕЛИКОМ (JSON): вопросы, чипсы и дословные ответы\n"
        "`APPROXIMATE_UI_CHIP` — огрублённый выбор из готовых механизмов, `VERBATIM_USER_FACT` — "
        "дословная реальность пользователя. Оба уже объяснены им самим: пересказ запрещён.\n"
        f"{paradox_funnel_payload(funnel)}\n\n"
        "## ПРОФИЛЬ ПОЛЬЗОВАТЕЛЯ (JSON)\n"
        f"{serialize_full_profile_for_llm(profile)}\n\n"
        "## АКТИВЫ И СУПЕРСИЛЫ (JSON): пятый слой памяти отдельным блоком\n"
        f"{_assets_memory_payload(profile)}\n"
        "## ПРОПУЩЕННЫЕ ПАРАМЕТРЫ (NOT_PROVIDED_BY_USER = неизвестность, НЕ ноль)\n"
        f"{not_provided_payload(context)}\n\n"
        f"{repair_block}"
        "## ИСТОЧНИКИ СИГНАЛА (JSON): чипс — грубый тег, свободный текст — факт и уточнение\n"
        f"{signal_sources_payload(context)}\n\n"
        "## ПАРАМЕТРЫ РОЯ\n"
        f"total_count: {total_count}\n"
        "categories: 6 — свободное распределение, НЕ квоты\n\n"
        "## ДАТА\n"
        f"{today.date().isoformat()}\n\n"
        "## НАПОМИНАНИЕ\n"
        f"Нужно ровно {total_count} гипотез, без дублей и без банальностей. "
        "Распределяй их по шести категориям туда, где есть реальная неопределённость: "
        "`root_reframing`, `economics_and_resources`, `strategy_and_mechanics`, `risk_and_constraints`, "
        "`cognitive_trap`, `hidden_payoff`. Квот нет: категория может быть пустой, а может собрать больше "
        "остальных, если именно там лежит непроверенная причина. Не выдавливай инженерно-ресурсную проблему "
        "в `hidden_payoff` или `cognitive_trap`: без сигнала в профиле и речи эти категории остаются пустыми. "
        "`title` — 10–30 слов в формате «[механизм] → [последствие]». Не телеграмма из 4–7 слов и не пересказ "
        "факта: разворачивай причинную связь до проверяемого механизма. `description` — одно короткое "
        "предложение с проверяемым маркером или следствием. Если пользователь уже назвал и объяснил факт "
        "в парадоксах, копай на этаж глубже: что этот факт защищает и почему выход из него ощущается как потеря. "
        "Все категории заняты ТОЛЬКО неизвестными причинами: известные факты живут в рамке реальности. "
        "Запрещено писать гипотезы вида «у тебя нулевой доход», «жена против», «нет подушки» — это факты, а не версии. "
        "`root_reframing` проверяет, не является ли сам запрос фасадом более базовой поломки; если открытые "
        "structural_anomalies есть, корневая версия обязана бить в их механизм. "
        "АНТИ-ПОПУГАЙ: тезисы из self_reported_admissions нельзя выдавать за гипотезы cognitive_trap и hidden_payoff — "
        "если человек уже сам это сказал, спрашивай, почему он в этом оказался и что удерживает поведение. "
        "Скрытая выгода и перенос — только те, которые пользователь НЕ называл. "
        "`cognitive_trap` и `hidden_payoff` должны опираться на contradictions_and_defenses и blind_spots профиля; "
        "если опоры нет — оставь эти категории пустыми, а не выдумывай драму. "
        "NOT_PROVIDED_BY_USER — это неизвестность: запрещено превращать пропуск в «подушки нет», "
        "«денег ноль», «срока нет». Тишина не имеет знака и не повышает приоритет версии. "
        "Уверенности независимы: initial_priority задаёт только стартовую вероятность фактора (25–60%), "
        "сумма по рою к 100% не нормируется — не бойся, что несколько версий окажутся сильными одновременно. "
        f"{SIGNAL_SOURCE_RULE} "
        "Верни только JSON по схеме."
    )


def agent3_system_prompt() -> str:
    base = _read_prompt(config.AGENT3_PROMPT_FILE, "agent 3")
    return _with_schema(
        base,
        {
            "probe_mode": Agent3ProbeOutput.model_json_schema(),
            "verdicts_mode": Agent3VerdictsOutput.model_json_schema(),
            "miss_recovery_mode": MissRecoveryOutput.model_json_schema(),
        },
        title="JSON SCHEMA (три режима)",
    )


def strategy_architect_system_prompt() -> str:
    """Системный промпт Strategy_Architect + схема пространства решений."""
    base = _read_prompt(config.AGENT6_PROMPT_FILE, "agent 6 (strategy architect)")
    return _with_schema(base, StrategyArchitectOutput.model_json_schema(), title="JSON SCHEMA (StrategyArchitectOutput)")


def _swarm_as_prompt_json(swarm: list[SwarmHypothesis], include_eliminated: bool = False) -> str:
    payload = [
        {
            "id": h.id,
            "slice": h.slice,
            "title": h.title,
            "description": h.description,
            "confidence": round(h.weight, 4),
            "status": h.status,
            "initial_priority": h.initial_priority,
            "profile_anchor": h.profile_anchor,
            "is_mutated": h.is_mutated,
        }
        for h in swarm
        if include_eliminated or h.status != "eliminated"
    ]
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


def _eliminated_as_prompt_json(swarm: list[SwarmHypothesis]) -> str:
    """Вычеркнутые версии: нужны для реабилитации, если новый факт доказывает именно их."""
    payload = [
        {"id": h.id, "slice": h.slice, "title": h.title, "confidence": round(h.weight, 4)}
        for h in swarm
        if h.status == "eliminated"
    ]
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


def slice_strength(swarm: list[SwarmHypothesis]) -> dict[str, dict[str, float | int]]:
    """Сила среза: максимум уверенности и число подтверждённых факторов.

    Срезы независимы: несколько срезов могут быть сильными одновременно — это и показывает блок.
    """
    result: dict[str, dict[str, float | int]] = {}
    for h in swarm:
        bucket = result.setdefault(h.slice, {"max_confidence": 0.0, "confirmed": 0, "living": 0})
        if h.status == "eliminated":
            continue
        bucket["living"] = int(bucket["living"]) + 1
        bucket["max_confidence"] = max(float(bucket["max_confidence"]), round(h.weight, 4))
        if h.status in ("confirmed", "winner"):
            bucket["confirmed"] = int(bucket["confirmed"]) + 1
    return result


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
            "model_miss": step.model_miss,
            "recovery": step.recovery,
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
    funnel: ParadoxFunnel | None = None,
    profile: UserProfile | None = None,
) -> str:
    living = [h for h in swarm if h.status == "active"]
    return (
        "## РЕЖИМ\n\nprobe\n\n"
        "## ФИНАЛЬНЫЙ КОНТЕКСТ (JSON)\n"
        f"{json.dumps(context.model_dump(mode='json'), ensure_ascii=False, separators=(',', ':'))}\n\n"
        "## РАМКА РЕАЛЬНОСТИ (verified_constraints, 100% ФАКТЫ — не тема для зонда)\n"
        f"{verified_frame_payload(context)}\n\n"
        "## СТРУКТУРНЫЕ АНОМАЛИИ (обязательная цель Зонда 1 или Зонда 2)\n"
        f"{anomalies_payload(context)}\n\n"
        "## ПРОФИЛЬ ПОЛЬЗОВАТЕЛЯ (JSON): 100% накопленной памяти, без срезов\n"
        f"{serialize_full_profile_for_llm(profile) if profile else '{}'}\n\n"
        "## УЖЕ НАЗВАНО ВСЛУХ (self_reported_admissions — не пережёвывать в карточках)\n"
        f"{admissions_payload(context)}\n\n"
        "## ВОРОНКА ПАРАДОКСОВ (JSON): вопросы и ответы, которые уже прозвучали\n"
        "`VERBATIM_USER_FACT` — дословный ответ пользователя, `APPROXIMATE_UI_CHIP` — огрублённый чипс. "
        "Не переспрашивай то, на что он уже ответил здесь.\n"
        f"{paradox_funnel_payload(funnel)}\n\n"
        "## АКТИВНЫЕ ГИПОТЕЗЫ (JSON)\n"
        f"{_swarm_as_prompt_json(living)}\n\n"
        "## СИЛА СРЕЗОВ (JSON): уверенность независима, срезы могут сработать одновременно\n"
        f"{json.dumps(slice_strength(swarm), ensure_ascii=False, separators=(',', ':'))}\n\n"
        "## ИСТОРИЯ ЗОНДОВ (JSON)\n"
        f"{_history_as_prompt_json(history)}\n\n"
        "## ПРОПУЩЕННЫЕ ПАРАМЕТРЫ (NOT_PROVIDED_BY_USER = неизвестность, НЕ ноль)\n"
        f"{not_provided_payload(context)}\n\n"
        "## ИСТОЧНИКИ СИГНАЛА (JSON): чипс — грубый тег, свободный текст — факт и уточнение\n"
        f"{signal_sources_payload(context, history)}\n\n"
        "## ГРАНИЦЫ ЦИКЛА\n"
        f"step: {step}\n"
        f"min_probes: {min_probes}\n"
        f"max_probes: {max_probes}\n\n"
        "## НАПОМИНАНИЕ\n"
        "Пропуск в калибровке — неизвестность: проверяй параметр, а не утверждай, что его нет. "
        "Уверенности независимы: сумма к 100% не нормируется, гипотезы из разных срезов могут быть сильны одновременно. "
        "АНТИ-ФАСАД: если в блоке структурных аномалий есть хоть одна запись или в рое живы версии среза "
        "root_reframing, Зонд 1 или Зонд 2 ОБЯЗАН проверять механизм именно этой открытой аномалии "
        "(например, откуда ресурс, в чём реальный «рывок», где поломка выше по течению), а не тему запроса. "
        "Шаблон «почему доход ноль» запрещён, если этот факт уже вскрыт в парадоксах или verified_constraints. "
        "ЗАПРЕЩЕНЫ зонды здравого смысла: «нельзя начинать при нуле дохода», «сначала нужна подушка», «рискованно при ребёнке» — "
        "на такое отвечают инстинктом выживания, Information Gain нулевой. "
        "НЕ ПЕРЕЖЁВЫВАЙ признания: выбор собственных слов пользователя из self_reported_admissions запрещён — копай глубже. "
        "Эмпирика прежде метафор: если не хватает твёрдых фактов (сколько людей видели продукт, какие шаги сделаны, "
        "какие цифры на кону) — зонд обязан проверить именно их, а не психологические образы. "
        "Карточки без трюизмов: каждая обязана проверять конкретную причину или механизм, а не банальность. "
        "Если активных много и они в зоне неопределённости — провокационные карточки на 3–4 разных механизма. "
        "Если верх очевиден — дерзкая развилка прямой проверки (direct_fork). "
        f"{SIGNAL_SOURCE_RULE} "
        "Не повторяй вопросы из истории и из воронки парадоксов: отвеченное — не тема нового зонда. "
        "Если в истории есть шаг с model_miss=true, его карточки и контур отброшены: следующий зонд "
        "обязан быть ортогонален им и проверять восстановленный рой, а не переспрашивать то же самое. "
        "Зондов всего 1–2: один ответ должен накрыть широкий круг активных гипотез по всему рою, "
        "включая смежные срезы, чтобы сразу отсеялось 40–60% версий и выделились confirmed-лидеры. "
        "Карточки ёмкие и проверяют конкретный механизм, а не трюизм. "
        "Открытые вопросы запрещены. Верни только JSON по схеме режима probe."
    )


def agent3_verdicts_user_prompt(
    context: FinalContextPayload,
    probe: Probe,
    answer: dict,
    swarm: list[SwarmHypothesis],
    funnel: ParadoxFunnel | None = None,
    profile: UserProfile | None = None,
) -> str:
    living = [h for h in swarm if h.status == "active"]
    chosen_labels = [
        option.label for option in probe.options if option.id in set(answer.get("option_ids") or [])
    ]
    not_chosen = [
        {"option_id": option.id, "label": option.label, "linked_hypothesis_ids": option.target_hypothesis_ids}
        for option in probe.options
        if option.id not in set(answer.get("option_ids") or [])
    ]
    return (
        "## РЕЖИМ\n\nverdicts\n\n"
        "## ЗОНД (JSON)\n"
        f"{json.dumps(probe.model_dump(mode='json'), ensure_ascii=False, separators=(',', ':'))}\n\n"
        "## ОТВЕТ ПОЛЬЗОВАТЕЛЯ (JSON)\n"
        f"{json.dumps(answer, ensure_ascii=False, separators=(',', ':'))}\n\n"
        "## ВЫБРАННЫЕ КАРТОЧКИ / ВАРИАНТЫ\n"
        f"{json.dumps(chosen_labels, ensure_ascii=False)}\n\n"
        "## НЕВЫБРАННЫЕ ВАРИАНТЫ (их гипотезы обязаны ослабнуть, а не остаться neutral)\n"
        f"{json.dumps(not_chosen, ensure_ascii=False)}\n\n"
        "## ПРОПУЩЕННЫЕ ПАРАМЕТРЫ (NOT_PROVIDED_BY_USER = неизвестность, НЕ ноль)\n"
        f"{not_provided_payload(context)}\n\n"
        "## РАМКА РЕАЛЬНОСТИ (verified_constraints, 100% ФАКТЫ — не гипотезы)\n"
        f"{verified_frame_payload(context)}\n\n"
        "## СТРУКТУРНЫЕ АНОМАЛИИ (что обязано быть затронуто вердиктами)\n"
        f"{anomalies_payload(context)}\n\n"
        "## УЖЕ НАЗВАНО ВСЛУХ (self_reported_admissions — не подтверждать как «открытие»)\n"
        f"{admissions_payload(context)}\n\n"
        "## ПРОФИЛЬ ПОЛЬЗОВАТЕЛЯ (JSON): 100% накопленной памяти, без срезов\n"
        f"{serialize_full_profile_for_llm(profile) if profile else '{}'}\n\n"
        "## ВОРОНКА ПАРАДОКСОВ (JSON): история ответов, которую нельзя переспрашивать\n"
        f"{paradox_funnel_payload(funnel)}\n\n"
        "## ИСТОЧНИКИ СИГНАЛА (JSON): чипс — грубый тег, свободный текст — факт и уточнение\n"
        f"{signal_sources_payload(context)}\n\n"
        "## АКТИВНЫЕ ГИПОТЕЗЫ (JSON)\n"
        f"{_swarm_as_prompt_json(living)}\n\n"
        "## ВЫЧЕРКНУТЫЕ ГИПОТЕЗЫ (JSON): support-вердикт реабилитирует, если новый факт доказывает именно её\n"
        f"{_eliminated_as_prompt_json(swarm)}\n\n"
        "## ФИНАЛЬНЫЙ КОНТЕКСТ (JSON)\n"
        f"{json.dumps(context.model_dump(mode='json'), ensure_ascii=False, separators=(',', ':'))}\n\n"
        "## НАПОМИНАНИЕ\n"
        "Оцени максимально широкий круг активных гипотез по всему рою, включая смежные срезы: "
        "за 1–2 зонда должно отсеяться 40–60% версий и выделиться confirmed-лидеры. "
        "Дробей не считай, их посчитает бэкенд. support_hard — максимум двум гипотезам. "
        "Свободный текст читай по смыслу: что человек отрицает и что невольно подтверждает. "
        "Правила жёсткие: гипотезы выбранных карточек — support_soft/support_hard; гипотезы невыбранных "
        "карточек — refute_soft/refute_hard, никогда neutral; при `partial` с текстом, отрицающим причину "
        "вопроса, цель получает neutral/refute_soft, а буст уходит гипотезам, которые подтверждает текст. "
        "Для direct_fork: hit подтверждает цели и снижает их конкурентов в том же срезе; miss — refute целей. "
        "Ширина важнее осторожности: одна цель в ответе — нарушение контракта, потому что тогда 15 гипотез "
        "остаются с дельтой 0.0% и отсечение не работает. "
        "Пропущенный параметр (NOT_PROVIDED_BY_USER) — неизвестность, не ноль. "
        "Штрафуй только то, что следует из ответа: привязка к выбранным/невыбранным механизмам или к тексту. "
        f"{SIGNAL_SOURCE_RULE} "
        "Если свободный ответ содержит существенно новый эмпирический факт (числа, реальные шаги, реакция рынка) — "
        "переоцени ВСЕ живые гипотезы строго относительно этого факта и верни `mutated_hypotheses`: 0–2 новые версии "
        "под новую картину (стартовую уверенность посчитает бэкенд). Без нового факта список мутаций пустой. "
        "Верни только JSON по схеме verdicts."
    )


def agent3_miss_recovery_user_prompt(
    context: FinalContextPayload,
    profile: UserProfile | None,
    swarm: list[SwarmHypothesis],
    history: list[ProbeStep],
    probe: Probe,
    miss_text: str,
    funnel: ParadoxFunnel | None = None,
) -> str:
    """Восстановление после промаха карточек: новые версии из слов пользователя, а не из шаблонов."""
    living = [h for h in swarm if h.status == "active"]
    return (
        "## РЕЖИМ\n\nmiss_recovery\n\n"
        "## ЧТО СЛУЧИЛОСЬ\n"
        "Пользователь нажал «всё мимо»: ни одна карточка предыдущего зонда не описывает его ситуацию. "
        "Это промах модели, а НЕ сопротивление пользователя и не доказательство его защиты. "
        "Нельзя останавливать воронку и нельзя повторять отброшенный контур карточек.\n\n"
        "## ПОЯСНЕНИЕ ПОЛЬЗОВАТЕЛЯ (VERBATIM_USER_FACT — опора восстановления)\n"
        f"{miss_text.strip()}\n\n"
        "## ОТБРОШЕННЫЙ ЗОНД (JSON): его варианты больше не предлагать в том же виде\n"
        f"{json.dumps(probe.model_dump(mode='json'), ensure_ascii=False, separators=(',', ':'))}\n\n"
        "## ФИНАЛЬНЫЙ КОНТЕКСТ (JSON)\n"
        f"{json.dumps(context.model_dump(mode='json'), ensure_ascii=False, separators=(',', ':'))}\n\n"
        "## РАМКА РЕАЛЬНОСТИ (verified_constraints, 100% ФАКТЫ)\n"
        f"{verified_frame_payload(context)}\n\n"
        "## СТРУКТУРНЫЕ АНОМАЛИИ (открытые пробелы)\n"
        f"{anomalies_payload(context)}\n\n"
        "## ВСКРЫТЫЕ ИСТИНЫ И ЗАКРЫТЫЕ АНОМАЛИИ (уже установлено, не пересказывать)\n"
        f"{truths_payload(context)}\n"
        f"{resolved_anomalies_payload(context)}\n\n"
        "## ПРОФИЛЬ ПОЛЬЗОВАТЕЛЯ (JSON): 100% накопленной памяти, без срезов\n"
        f"{serialize_full_profile_for_llm(profile) if profile else '{}'}\n\n"
        "## ВОРОНКА ПАРАДОКСОВ (JSON): что пользователь уже объяснил\n"
        f"{paradox_funnel_payload(funnel)}\n\n"
        "## ЖИВЫЕ ГИПОТЕЗЫ (JSON)\n"
        f"{_swarm_as_prompt_json(living)}\n\n"
        "## ВЫЧЕРКНУТЫЕ ГИПОТЕЗЫ (JSON): их контур отброшен, не воскрешать без нового факта\n"
        f"{_eliminated_as_prompt_json(swarm)}\n\n"
        "## ИСТОРИЯ ЗОНДОВ (JSON)\n"
        f"{_history_as_prompt_json(history)}\n\n"
        "## КОНТРАКТ ВОССТАНОВЛЕНИЯ\n"
        "Верни 2–4 НОВЫЕ гипотезы, которые объясняют ситуацию на шаг глубже отброшенных карточек: "
        "скрытый каузальный узел, системная блокировка действия или ошибка выбора модели. "
        "Опирайся на дословное пояснение пользователя. Запрещено повторять заголовки вычеркнутых "
        "гипотез и пересказывать synthesized_truths / resolved_anomalies. "
        "`read` — одна жёсткая фраза о том, что стало ясно. `next_focus` — куда смотреть следующему зонду. "
        "Верни только JSON по схеме режима miss_recovery."
    )


# ─────────────────────────────────────────────────────────────────────────────
# Итерация 3: Агент 4 (Tough_Strategist) — три режима
# ─────────────────────────────────────────────────────────────────────────────

AGENT4_PROMPTS = {
    "dossier": (lambda: config.AGENT4_PROMPT_FILE, Agent4DossierOutput, "досье"),
    "deep_dive": (lambda: config.AGENT4_DEEP_DIVE_FILE, Agent4DeepDiveOutput, "углубление"),
    "challenge": (lambda: config.AGENT4_CHALLENGE_FILE, Agent4CrossExamOutput, "кросс-экзамен"),
}


def agent4_system_prompt(mode: str = "dossier") -> str:
    """Системный промпт Агента 4 под конкретный режим + JSON Schema этого режима."""
    if mode not in AGENT4_PROMPTS:
        raise ValueError(f"unknown agent 4 mode: {mode}")
    path_getter, model, label = AGENT4_PROMPTS[mode]
    base = _read_prompt(path_getter(), f"agent 4 ({label})")
    return _with_schema(base, model.model_json_schema(), title=f"JSON SCHEMA (режим {mode})")


def _dossier_swarm_payload(
    swarm: list[SwarmHypothesis],
    note: str = "",
    profile: UserProfile | None = None,
) -> str:
    """Иерархия правды Радара для Агента 4.

    ``CONFIRMED_FACTORS`` — единственная основа диагноза (confirmed, а при их отсутствии —
    живые с уверенностью >= 0.55). ``EXCLUDED_HYPOTHESES`` приходят отдельным строгим тегом.
    """
    facts = dossier_plan.confirmed_factors(swarm)
    fact_ids = {h.id for h in facts}
    living = sorted((h for h in swarm if h.status != "eliminated"), key=lambda h: h.weight, reverse=True)
    others = [h for h in living if h.id not in fact_ids]
    winners = (facts + others)[:3]
    slices = {}
    for slice_name in (
        "root_reframing",
        "economics_and_resources",
        "strategy_and_mechanics",
        "risk_and_constraints",
        "cognitive_trap",
        "hidden_payoff",
    ):
        slices[slice_name] = {
            "max_confidence": round(dossier_plan.slice_peak(swarm, slice_name), 4),
            "confirmed_factors": len([h for h in facts if h.slice == slice_name]),
        }
    payload = {
        "CONFIRMED_FACTORS": [
            {
                "id": h.id,
                "slice": h.slice,
                "title": h.title,
                "description": h.description,
                "confidence": round(h.weight, 4),
                "status": h.status,
                "is_mutated": h.is_mutated,
                "profile_anchor": h.profile_anchor,
            }
            for h in facts
        ],
        "confirmed_factor_ids": sorted(fact_ids),
        "OTHER_LIVING": [
            {"id": h.id, "slice": h.slice, "title": h.title, "confidence": round(h.weight, 4)} for h in others[:6]
        ],
        # верх для коротких блоков и цитат: подтверждённые факторы идут первыми
        "winners": [
            {
                "id": h.id,
                "slice": h.slice,
                "title": h.title,
                "description": h.description,
                "weight": round(h.weight, 4),
                "status": h.status,
                "profile_anchor": h.profile_anchor,
                "is_mutated": h.is_mutated,
            }
            for h in winners
        ],
        "SLICE_STRENGTH": slices,
        "attribution_max_confidence": round(dossier_plan.slice_peak(swarm, "cognitive_trap"), 4),
        "hidden_context_max_confidence": round(dossier_plan.slice_peak(swarm, "hidden_payoff"), 4),
        "hidden_context_confirmed": slices["hidden_payoff"]["confirmed_factors"],
        "hidden_context_eliminated": not [
            h for h in swarm if h.slice == "hidden_payoff" and h.status != "eliminated"
        ],
        "swarm_note": note,
    }
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


def _excluded_hypotheses_block(swarm: list[SwarmHypothesis]) -> str:
    """Снятые версии — только короткие заголовки под строгим тегом, без описаний.

    Описание отсечённой гипотезы модель пересказывает как «её механику», и отброшенная версия
    возвращается в диагноз. Поэтому здесь нет ни description, ни веса, ни среза — только имя,
    чтобы модель не могла зацепиться за формулировку.
    """
    eliminated = [h for h in swarm if h.status == "eliminated"]
    header = (
        "## EXCLUDED_HYPOTHESES (STRICTLY DO NOT USE OR MENTION)\n"
        "Ниже — только заголовки проверенных тупиков. Их нельзя упоминать в досье ни как причину, "
        "ни как «механику», ни в отрицательном ключе («снята, но…»): для диагноза их не существует.\n"
    )
    if not eliminated:
        return header + "- нет: ни одна гипотеза не отсечена\n\n"
    lines = "\n".join(f"- {h.id}: {h.title}" for h in eliminated)
    return f"{header}{lines}\n\n"


def _hard_constraints_lines(context: FinalContextPayload) -> list[str]:
    """Жёсткие физические ограничения из рамки: только проверяемые факты, без интерпретаций."""
    lines: list[str] = []
    for entry in context.verified_constraints or context.confirmed_constraints:
        if entry.answers:
            lines.append(f"{entry.parameter}: {', '.join(entry.answers)}")
    for anomaly in context.structural_anomalies:
        # только проверяемый физический блокер; остальные аномалии — гипотезы, а не «жёсткие факты»
        if anomaly.id == "income_zero_with_obligations":
            lines.append(f"Аномалия {anomaly.id}: {anomaly.anomaly}")
    for item in context.not_provided:
        lines.append(f"Не названо (неизвестность, не ноль): {item.parameter}")
    return lines[:12]


def strategy_architect_user_prompt(
    context: FinalContextPayload,
    profile: UserProfile,
    swarm: list[SwarmHypothesis],
    diagnosis: DiagnosisSummary | None,
    *,
    swarm_note: str = "",
    funnel: ParadoxFunnel | None = None,
    today: datetime | None = None,
) -> str:
    """Пользовательский промпт Агента 6: пространство решений поверх фактов, а не догадок."""
    today = today or datetime.now()
    diagnosis_payload = (
        diagnosis.model_dump(mode="json")
        if diagnosis is not None
        else {"status": "unknown", "reason": "воронка не остановлена", "winner_ids": [], "probes_used": 0}
    )
    confirmed = dossier_plan.confirmed_factors(swarm)
    confirmed_payload = json.dumps(
        [
            {
                "id": fact.id,
                "slice": fact.slice,
                "title": fact.title,
                "description": fact.description,
                "confidence": round(fact.weight, 4),
                "status": fact.status,
            }
            for fact in confirmed
        ],
        ensure_ascii=False,
        separators=(",", ":"),
    )
    hard_lines = _hard_constraints_lines(context)
    hard_block = "\n".join(f"- {line}" for line in hard_lines) if hard_lines else "- Жёсткие ограничения явно не названы."
    return (
        "## РЕЖИМ\n\nstrategy_architect\n\n"
        "## ФИНАЛЬНЫЙ КОНТЕКСТ (JSON)\n"
        f"{json.dumps(context.model_dump(mode='json'), ensure_ascii=False, separators=(',', ':'))}\n\n"
        "## ПРОФИЛЬ ПОЛЬЗОВАТЕЛЯ (JSON)\n"
        f"{serialize_full_profile_for_llm(profile)}\n\n"
        "## АКТИВЫ И СУПЕРСИЛЫ (assets_and_superpowers — опора рычага)\n"
        f"{_assets_memory_payload(profile)}\n"
        "Приоритетный ход обязан опираться хотя бы на один подтверждённый актив. Если активов нет — "
        "не выдумывай их и назови, какой актив создаётся в Фазе 0.\n\n"
        "## РАДАР: ИЕРАРХИЯ ПРАВДЫ (JSON)\n"
        f"{_dossier_swarm_payload(swarm, swarm_note, profile)}\n\n"
        f"{_excluded_hypotheses_block(swarm)}"
        "## CONFIRMED_FACTORS (JSON): опора маршрутов\n"
        f"{confirmed_payload}\n\n"
        "## VERIFIED_CONSTRAINTS (100% ФАКТЫ — рамка реальности, не обсуждается)\n"
        f"{verified_frame_payload(context)}\n\n"
        "## ЖЁСТКИЕ ОГРАНИЧЕНИЯ (сводка для hard_constraints_summary)\n"
        f"{hard_block}\n\n"
        "## NOT_PROVIDED_BY_USER (неизвестность, а не ноль)\n"
        f"{not_provided_payload(context)}\n\n"
        "## PARADOX_FUNNEL (JSON)\n"
        f"{paradox_funnel_payload(funnel)}\n\n"
        "## ДИАГНОСТИКА (JSON)\n"
        f"{json.dumps(diagnosis_payload, ensure_ascii=False, separators=(',', ':'))}\n\n"
        "## ДАТА\n"
        f"{today.date().isoformat()}\n\n"
        "## НАПОМИНАНИЕ\n"
        "Спроектируй 2–3 маршрута с разной архитектурой ставки: А — снятие Блокера 0, "
        "Б — локальная оптимизация внутри текущих ограничений, В — форсированный сдвиг режима. "
        "Не выдавай три редакции одной тактики. Реальная физическая, правовая или силовая угроза — "
        "не «паранойя» и не «страх»: она входит в hard_constraints_summary и влияет на вердикт. "
        "Если маршрут требует снятия блокера, ставь requires_blocker_zero и называй измеримый порог "
        "в first_condition. Каждый маршрут опирается на assets_and_superpowers: в core_mechanism раздели "
        "Фазу 0 (2–6 недель, снятие блокера и подключение актива) и Фазу 1 (1–3 месяца, основной маневр), "
        "а first_condition сделай измеримым порогом перехода. Если хвост несимметричен — high_tail_risk, "
        "даже когда средний сценарий красив. Не обещай всю перестройку за 48 часов. "
        "Не выдумывай числа и не возвращай EXCLUDED_HYPOTHESES. Верни только JSON по схеме."
    )


def _dossier_history_payload(history: list[ProbeStep]) -> str:
    payload = [
        {
            "step": step.step,
            "probe_type": step.probe.probe_type,
            "question": step.probe.question,
            "options": [o.label for o in step.probe.options],
            "chosen_labels": [o.label for o in step.probe.options if o.id in step.answer.option_ids],
            "free_text": step.answer.free_text,
            "nothing_fits": step.answer.nothing_fits,
            "read": step.read,
        }
        for step in history
    ]
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


def _strategy_space_payload(strategy_space: StrategySpace | None) -> str:
    """Полное пространство решений: досье строится под выбор, но видит и альтернативы."""
    if strategy_space is None or not strategy_space.routes:
        return "Маршрут не выбран: это legacy-сессия без этапа 05; досье строится как раньше.\n"
    selected = strategy_space.route(strategy_space.selected_route_id or "")
    if selected is None:
        return (
            "Маршрут ещё не выбран. Досье не должно маскировать выбор: если пользователь не выбрал "
            "маршрут, синтез не начинается.\n"
        )
    payload = {
        "status": strategy_space.status,
        "hard_constraints_summary": strategy_space.hard_constraints_summary,
        "offered_routes": [route.model_dump(mode="json") for route in strategy_space.routes],
        "selected_route": selected.model_dump(mode="json"),
        "user_route_note": strategy_space.user_route_note,
    }
    return (
        "Это полное пространство решений этапа 05. Человек выбрал маршрут сам; досье строится "
        "ТОЛЬКО под `selected_route`, а `offered_routes` нужны как контекст развилки, а не как "
        "приглашение предложить другой маршрут. Не обесценивай честную цену выбора и не подменяй "
        "его механизм.\n"
        "- verdict: корень тупика и почему именно выбранный маршрут атакует этот узел;\n"
        "- reality_vs_strategy: стресс-тест выбранного маршрута о verified_constraints и life_nuances "
        "(время, деньги, дети, безопасность) — что проходит и где нужен Блокер 0;\n"
        "- self_deception: только подтверждённое когнитивное искажение. Рациональная защита от "
        "асимметричного невосполнимого ущерба (насилие, шантаж, преследование, потеря жилья или "
        "базового дохода ребёнка) — НЕ паранойя, НЕ «требование нулевого риска» и НЕ оправдание паузы;\n"
        "- failure_modes: 2–3 конкретные точки, где выбранный маршрут сломается в ближайшие 2–4 недели, "
        "и страховка к каждой;\n"
        "- leverage_action: Стоп-лист → Фаза 0 (2–6 недель) с измеримым порогом перехода → Фаза 1 "
        "(1–3 месяца) → первый открывающий шаг (48 часов–7 дней) с критерием срыва и ценой бездействия. "
        "Это точный запуск выбранного маршрута с учётом user_route_note и assets_and_superpowers, без "
        "команды «сделай то, что ты только что отверг».\n"
        f"{json.dumps(payload, ensure_ascii=False, separators=(',', ':'))}\n"
    )


def _assets_memory_payload(profile: UserProfile) -> str:
    """Пятый слой отдельным блоком: активы не должны теряться в общем JSON профиля."""
    payload = [
        {
            "id": item.id,
            "category": item.category,
            "asset": item.asset,
            "leverage_potential": item.leverage_potential,
            "evidence": item.evidence,
            "confidence": item.confidence,
            "source": item.source,
        }
        for item in profile.assets_and_superpowers
    ]
    if not payload:
        return "Активов пока нет: ищи доказанные сильные стороны в этой сессии, но не выдумывай их.\n"
    return (
        "Это уже известные активы. Похожий актив не дублируй: работай по его `id` через "
        "`reinforce` (новое доказательство) или `update` (уточнение формулировки).\n"
        f"{json.dumps(payload, ensure_ascii=False, separators=(',', ':'))}\n"
    )


def _strategy_memory_payload(strategy_space: StrategySpace | None) -> str:
    """Выбор маршрута как поведенческий сигнал памяти, а не как приговор личности."""
    if strategy_space is None or not strategy_space.routes:
        return (
            "Этап 05 в этой сессии не пройден. Не выдумывай выбор маршрута и не превращай отсутствие "
            "развилки в черту.\n"
        )
    selected = strategy_space.route(strategy_space.selected_route_id or "")
    payload = {
        "status": strategy_space.status,
        "selected_route_id": selected.id if selected else None,
        "selected_route": selected.model_dump(mode="json") if selected else None,
        "offered_routes": [route.model_dump(mode="json") for route in strategy_space.routes],
        "user_route_note": strategy_space.user_route_note,
        "hard_constraints_summary": strategy_space.hard_constraints_summary,
    }
    return (
        "Выбор маршрута — реальное действие, а не мнение модели. Он может быть поведенческим сигналом "
        "для `traits_and_cognitive` только как кросс-ситуативная склонность: менять инфраструктуру "
        "системно или искать обратимый локальный компромисс. Не записывай в черту предметную лексику "
        "маршрута и детали одной ситуации.\n"
        "Рациональная осторожность перед асимметричным невосполнимым риском (насилие, шантаж, "
        "преследование, потеря жилья или базового дохода ребёнка) — НЕ патология и НЕ «требование "
        "нулевого риска». Такое ограничение среды фиксируется в `life_nuances` как факт безопасности, "
        "если оно подтверждено словами или жёсткими ограничениями. Запрещено писать в `traits` "
        "«требует нулевого риска», «паранойя», «обобщает два эпизода на всех», если человек защищается "
        "от реального ущерба.\n"
        "`contradiction_ops` и высокий `resistance_level` не создаются из промахов карточек в зонде "
        "(«всё мимо»): это сигнал качества модели. Противоречие — только объективный поведенческий "
        "разрыв или реальная реакция `[Оспорить]` с вердиктом `resistance`.\n"
        f"{json.dumps(payload, ensure_ascii=False, separators=(',', ':'))}\n"
    )


def _risk_boundary_payload(
    context: FinalContextPayload,
    profile: UserProfile,
    strategy_space: StrategySpace | None,
) -> str:
    """Явная граница: подтверждённый асимметричный риск — среда, а не патология."""
    markers = risk_boundary.asymmetric_risk_markers(context, profile, strategy_space)
    if not markers:
        return ""
    lines = "\n".join(f"- {line}" for line in markers)
    return (
        "## ГРАНИЦА РИСК/ЗАЩИТА (детерминированная проверка)\n"
        "В рамке есть асимметричный невосполнимый риск, а в пространстве маршрутов — рискованный вариант.\n"
        f"{lines}\n"
        "Это ограничение среды, а не «требование нулевого риска», не паранойя и не оправдание паузы. "
        "Осторожность здесь рациональна. `self_deception` может появиться только как отдельное "
        "подтверждённое искажение и не может состоять из самого факта отказа от рискованного шага.\n"
    )


def _dossier_inputs(
    context: FinalContextPayload,
    profile: UserProfile,
    swarm: list[SwarmHypothesis],
    history: list[ProbeStep],
    diagnosis: DiagnosisSummary | None,
    swarm_note: str = "",
    funnel: ParadoxFunnel | None = None,
    strategy_space: StrategySpace | None = None,
) -> str:
    diagnosis_payload = (
        diagnosis.model_dump(mode="json")
        if diagnosis is not None
        else {"status": "unknown", "reason": "воронка не остановлена", "winner_ids": [], "probes_used": len(history)}
    )
    root_facts = dossier_plan.root_causes(swarm)
    root_payload = json.dumps(
        [
            {
                "id": h.id,
                "title": h.title,
                "description": h.description,
                "confidence": round(h.weight, 4),
                "status": h.status,
            }
            for h in root_facts
        ],
        ensure_ascii=False,
        separators=(",", ":"),
    )
    if not root_facts:
        root_payload += "  # подтверждённого корня нет: рамку задают structural_anomalies"
    blocker = dossier_plan.feasibility_blocker(context)
    feasibility_payload = (
        json.dumps(blocker, ensure_ascii=False, separators=(",", ":"))
        if blocker
        else '{"blocker": null}  # базовый ресурс не пробит: физический блокер не срабатывает'
    )
    return (
        "## ФИНАЛЬНЫЙ КОНТЕКСТ (JSON)\n"
        f"{json.dumps(context.model_dump(mode='json'), ensure_ascii=False, separators=(',', ':'))}\n\n"
        "## VERIFIED_CONSTRAINTS (100% ФАКТЫ — рамка реальности, не обсуждается)\n"
        f"{verified_frame_payload(context)}\n\n"
        "## SELF_REPORTED_ADMISSIONS (ALREADY KNOWN TO USER — НЕ ИНСАЙТ И НЕ НАХОДКА)\n"
        f"{admissions_payload(context)}\n\n"
        "## STRUCTURAL_ANOMALIES (ТОЛЬКО неразрешённые корневые пробелы)\n"
        f"{anomalies_payload(context)}\n\n"
        "## RESOLVED_IN_PARADOXES (установленные факты из ответов — НЕ неизвестность)\n"
        "Нельзя писать, что эти данные «не названы», «скрыты» или «неизвестны»: пользователь уже "
        "объяснил их в воронке.\n"
        f"{resolved_anomalies_payload(context)}\n\n"
        "## SYNTHESIZED_TRUTHS (вскрытые воронкой парадоксов объяснения — не гипотезы)\n"
        f"{truths_payload(context)}\n\n"
        "## PARADOX_FUNNEL (JSON): твёрдая доказательная база, а не сырьё для догадок\n"
        "`VERBATIM_USER_FACT` и `synthesized_truths` — часть доказательной базы наравне с рамкой. "
        "`APPROXIMATE_UI_CHIP`, уточнённый в `free_text`, не является противоречием.\n"
        f"{paradox_funnel_payload(funnel)}\n\n"
        "## CONFIRMED_ROOT_CAUSES (подтверждённые гипотезы среза root_reframing)\n"
        f"{root_payload}\n\n"
        f"## ROOT_REFRAMING_REQUIRED: {'true' if dossier_plan.reframing_required(swarm, context) else 'false'}\n\n"
        "## FEASIBILITY GATE (JSON): физический блокер, если базовый ресурс пробит\n"
        f"{feasibility_payload}\n\n"
        "## ПРОФИЛЬ ПОЛЬЗОВАТЕЛЯ (JSON)\n"
        f"{serialize_full_profile_for_llm(profile)}\n\n"
        "## АКТИВЫ И СУПЕРСИЛЫ (assets_and_superpowers — фундамент маршрутов)\n"
        f"{_assets_memory_payload(profile)}\n"
        "Маршрут без опоры на подтверждённый актив запрещён. Если активов нет, назови, какой актив "
        "создаётся в Фазе 0.\n\n"
        "## РАДАР: ИЕРАРХИЯ ПРАВДЫ (JSON)\n"
        f"{_dossier_swarm_payload(swarm, swarm_note, profile)}\n\n"
        f"{_excluded_hypotheses_block(swarm)}"
        "## ПРОПУЩЕННЫЕ ПАРАМЕТРЫ (NOT_PROVIDED_BY_USER = неизвестность, НЕ ноль)\n"
        f"{not_provided_payload(context)}\n\n"
        "Пропуск калибровки — это отсутствие данных, а не доказанный ноль: нельзя писать «денег нет», "
        "«срока нет», «подушки нет» и нельзя достраивать значение за пользователя.\n\n"
        "## ИСТОЧНИКИ СИГНАЛА (JSON): чипс калибровки — грубый тег, свободный текст — факт и уточнение\n"
        f"{signal_sources_payload(context, history)}\n\n"
        f"## ПРАВИЛО УТОЧНЕНИЯ\n{SIGNAL_SOURCE_RULE}\n\n"
        "## ИСТОРИЯ ЗОНДОВ (JSON)\n"
        f"{_dossier_history_payload(history)}\n\n"
        "## ДИАГНОСТИКА (JSON)\n"
        f"{json.dumps(diagnosis_payload, ensure_ascii=False, separators=(',', ':'))}\n\n"
        "## ВЫБРАННЫЙ МАРШРУТ (ОБЯЗАТЕЛЬНЫЙ КОНТРАКТ)\n"
        f"{_strategy_space_payload(strategy_space)}\n"
        f"{_risk_boundary_payload(context, profile, strategy_space)}"
    )


BLOCK_GOALS: dict[str, str] = {
    "verdict": "корневая сборка из CONFIRMED_FACTORS + почему выбранный маршрут атакует именно этот узел",
    "reality_vs_strategy": "стресс-тест выбранного маршрута о verified_constraints и life_nuances: что проходит, где Блокер 0",
    "self_deception": "только подтверждённое когнитивное искажение; НЕ реальный риск, защита или «паранойя»",
    "hidden_context": "вторичная выгода и скрытый перенос — только при подтверждённом срезе ≥ 0.65",
    "failure_modes": "2–3 точки срыва именно выбранного маршрута в ближайшие 2–4 недели + страховка",
    "leverage_action": (
        "дорожная карта под selected_route и assets_and_superpowers: Стоп-лист → Фаза 0 (2–6 недель) "
        "с измеримым порогом перехода → Фаза 1 (1–3 месяца) → первый шаг (48 часов–7 дней) + критерий срыва "
        "и цена бездействия; без жизненных перестроек за 48 часов"
    ),
}


def agent4_dossier_user_prompt(
    context: FinalContextPayload,
    profile: UserProfile,
    swarm: list[SwarmHypothesis],
    history: list[ProbeStep],
    diagnosis: DiagnosisSummary | None,
    swarm_note: str = "",
    funnel: ParadoxFunnel | None = None,
    today: datetime | None = None,
    strategy_space: StrategySpace | None = None,
) -> str:
    today = today or datetime.now()
    plan = dossier_plan.block_plan(swarm, profile, context, strategy_space)
    plan_lines = "\n".join(
        f"{index:02d}. `{block_id}` — {BLOCK_GOALS.get(block_id, block_id)}"
        for index, block_id in enumerate(plan, start=1)
    )
    return (
        "## РЕЖИМ\n\ndossier\n\n"
        f"{_dossier_inputs(context, profile, swarm, history, diagnosis, swarm_note, funnel, strategy_space)}"
        f"## БЛОКИ ЭТОЙ СЕССИИ (ровно {len(plan)}, строго в этом порядке)\n"
        f"{plan_lines}\n\n"
        "## ЧЕГО В ЭТОЙ СЕССИИ НЕТ\n"
        f"{_absent_blocks_note(plan)}\n\n"
        "## ДАТА\n"
        f"{today.date().isoformat()}\n\n"
        "## НАПОМИНАНИЕ\n"
        "Пиши только во втором лице: «ты», «твой», «тебе». Слова «человек», «пользователь», «клиент», "
        "«он/она» о собеседнике запрещены. Верни ровно те блоки, что перечислены выше, — ни больше, ни меньше: "
        "отсутствующие блоки не заменяются заглушками и водой. Блоки — разные зоны ответственности: ни один тезис "
        "и ни одна цитата не повторяются между блоками, одна и та же дословная цитата допустима один раз "
        "на всё досье. Основа диагноза — CONFIRMED_FACTORS: главный вердикт и причинно-следственные связи "
        "строятся только на них и на подтверждённых фактах реальности. EXCLUDED_HYPOTHESES не упоминаются ни "
        "в каком виде и никогда не становятся центральной идеей досье, даже если похожая формулировка мелькала "
        "в сырых ответах зондов. Пропуск из NOT_PROVIDED_BY_USER — неизвестность, не ноль. "
        "Карточки и чипсы калибровки — огрублённые теги: свободный текст их уточняет, и это не самообман. "
        "ПЯТЬ ЖЕЛЕЗНЫХ ПРАВИЛ. "
        "1) Анти-Попугай: всё из SELF_REPORTED_ADMISSIONS уже известно пользователю — это не «находка», "
        "не «скрытый контекст» и не диагноз ИИ. Ссылайся только как на точку отсчёта: «ты сам видишь X — "
        "но пропустил Y за ним». "
        "2) Смена рамки: если ROOT_REFRAMING_REQUIRED=true, verdict обязан перевернуть постановку вопроса "
        "(«ты пришёл решать X, но это ложный фасад; настоящая авария на уровень выше: корень»), а не "
        "пересказывать исходный запрос. "
        "3) Выбранный маршрут: если в ВЫБРАННЫЙ МАРШРУТ есть selected_route_id, все блоки и leverage_action "
        "строятся только под selected_route, с учётом user_route_note. Не предлагай другой маршрут и не "
        "обесценивай его честную цену; при requires_blocker_zero рычаг начинается с Блокера 0. "
        "4) Граница риска и защиты: если выбранный маршрут несёт асимметричный невосполнимый риск "
        "(насилие, шантаж, преследование, потеря жилья или базового дохода ребёнка), осторожность человека "
        "нельзя называть «паранойей», «требованием нулевого риска» или «оправданием паузы». Это "
        "рациональная защита среды; self_deception в таком случае — только отдельное подтверждённое "
        "искажение, а не сам факт отказа от рискованного шага. "
        "5) Feasibility Gate и дорожная карта: если в FEASIBILITY GATE есть блокер, в reality_vs_strategy нельзя "
        "писать, что «нет денег — катастрофизация без расчёта», и нельзя советовать за 48 часов просто посчитать "
        "дефицит; в leverage_action сначала Стоп-лист (основной вопрос прямо снимается с повестки на указанный "
        "срок как физически неисполнимый), затем Фаза 0 на пробитие блокера с измеримым порогом перехода, Фаза 1 "
        "и только потом первый открывающий шаг на 48 часов–7 дней. Сложные жизненные перестройки не обещаются "
        "за 48 часов: 48 часов — горизонт только первого шага. Приоритетный ход опирается на "
        "assets_and_superpowers; ни один ход не должен требовать действия, которое человек только что отверг. "
        "failure_modes называет 2–3 конкретные точки срыва именно выбранного маршрута на горизонте "
        "2–4 недель и страховку к каждой, а не общие риски вообще. "
        "evidence_refs — короткие человеческие ярлыки на русском («Фактор: нет даты решения», "
        "«Обязательства: ипотека 41 000 ₽», «Зонд 4: воронка 30/15/3», «Парадокс 1: источник жизни сейчас», "
        "«Парадокс 3: свободный ответ»): технические ключи вида "
        "калибровка.demand_signal, гипотеза.H03, отсечено.H06 запрещены. Ссылка на парадокс — "
        "такая же твёрдая ссылка, как на факт рамки. "
        "Верни только JSON по схеме режима dossier."
    )


def _absent_blocks_note(plan: list[str]) -> str:
    # root_reframing — legacy-значение для старых сессий: в плане его больше нет,
    # но и перечислять его как «пропущенный блок» в промпте нельзя.
    absent = [block_id for block_id in DOSSIER_BLOCK_IDS if block_id not in plan and block_id != "root_reframing"]
    if not absent:
        return "ничего не пропущено"
    labels = ", ".join(f"`{block_id}`" for block_id in absent)
    return (
        f"{labels} — срез не подтверждён Радаром, поэтому блок не нужен. Не выдумывай психологическую драму "
        "и не пиши «здесь пусто»: если срез не сработал, его просто нет в досье."
    )


def _block_as_prompt_json(block: DossierBlock) -> str:
    return json.dumps(
        {
            "id": block.id,
            "title": block.title,
            "content": block.content,
            "evidence_refs": block.evidence_refs,
            "feedback": block.feedback,
            "interactions": [
                {
                    "type": item.type,
                    "mode": item.mode,
                    "user_note": item.user_note,
                    "strategist_reply": item.strategist_reply[:1200],
                    "updated_content": (item.updated_content or "")[:1200] or None,
                }
                for item in block.interactions[-4:]
            ],
        },
        ensure_ascii=False,
        separators=(",", ":"),
    )


def agent4_deep_dive_user_prompt(
    block: DossierBlock,
    context: FinalContextPayload,
    profile: UserProfile,
    swarm: list[SwarmHypothesis],
    history: list[ProbeStep],
    diagnosis: DiagnosisSummary | None,
    swarm_note: str = "",
    funnel: ParadoxFunnel | None = None,
    today: datetime | None = None,
    strategy_space: StrategySpace | None = None,
) -> str:
    today = today or datetime.now()
    return (
        "## РЕЖИМ\n\ndeep_dive\n\n"
        "## БЛОК ДОСЬЕ (JSON)\n"
        f"{_block_as_prompt_json(block)}\n\n"
        f"{_dossier_inputs(context, profile, swarm, history, diagnosis, swarm_note, funnel, strategy_space)}"
        "## ДАТА\n"
        f"{today.date().isoformat()}\n\n"
        "## НАПОМИНАНИЕ\n"
        "Только второе лицо: «ты», «твой», «тебе»; «человек», «пользователь», «клиент», «он/она» "
        "о собеседнике запрещены. Углубляй только этот блок: механика из 3–5 звеньев, сценарий провала, "
        "сценарий выхода и острый проверочный вопрос в конце. Не повторяй текст блока, не пересказывай "
        "цитаты из досье повторно и не переходи к другим темам. Снятые версии из EXCLUDED_HYPOTHESES "
        "не упоминаются. Если ВЫБРАННЫЙ МАРШРУТ содержит selected_route_id, углубление не меняет маршрут "
        "и не предлагает альтернативный. Верни только JSON по схеме режима deep_dive."
    )


def agent4_challenge_user_prompt(
    block: DossierBlock,
    user_note: str,
    context: FinalContextPayload,
    profile: UserProfile,
    swarm: list[SwarmHypothesis],
    history: list[ProbeStep],
    diagnosis: DiagnosisSummary | None,
    swarm_note: str = "",
    funnel: ParadoxFunnel | None = None,
    today: datetime | None = None,
    strategy_space: StrategySpace | None = None,
) -> str:
    today = today or datetime.now()
    objection = json.dumps({"action": "challenge", "user_note": user_note.strip()}, ensure_ascii=False)
    return (
        "## РЕЖИМ\n\nchallenge\n\n"
        "## БЛОК ДОСЬЕ (JSON)\n"
        f"{_block_as_prompt_json(block)}\n\n"
        "## ВОЗРАЖЕНИЕ ПОЛЬЗОВАТЕЛЯ (JSON)\n"
        f"{objection}\n\n"
        f"{_dossier_inputs(context, profile, swarm, history, diagnosis, swarm_note, funnel, strategy_space)}"
        "## ДАТА\n"
        f"{today.date().isoformat()}\n\n"
        "## НАПОМИНАНИЕ\n"
        "Только второе лицо: «ты», «твой», «тебе»; «человек», «пользователь», «клиент», «он/она» "
        "о собеседнике запрещены. Сначала проверь возражение по фактам: история зондов, слои профиля, "
        "калибровка. Согласие допустимо только при новом факте или проверяемой ошибке вывода. "
        "Снятые версии из EXCLUDED_HYPOTHESES не упоминаются даже как «снятая, но проявилась». "
        "resistance → держи позицию, updated_content = null. model_miss → полная новая редакция блока "
        "в updated_content. Если выбран маршрут, редакция не может подменить его другим маршрутом. "
        "Верни только JSON по схеме режима challenge."
    )


# ─────────────────────────────────────────────────────────────────────────────
# Итерация 4: Агент 5 (Memory_Consolidator) — патч памяти
# ─────────────────────────────────────────────────────────────────────────────


def agent5_system_prompt() -> str:
    base = _read_prompt(config.AGENT5_PROMPT_FILE, "agent 5 (memory consolidator)")
    return _with_schema(base, MemoryPatch.model_json_schema(), title="JSON SCHEMA (MemoryPatch)")


def _dossier_reactions_payload(dossier: Dossier | None) -> str:
    """Досье и реакции: главный источник патча. Полный текст блоков не нужен, нужны цитаты и вердикты."""
    if dossier is None:
        return json.dumps({"status": "нет досье"}, ensure_ascii=False)
    blocks = []
    for block in dossier.blocks:
        blocks.append(
            {
                "id": block.id,
                "title": block.title,
                "content_excerpt": block.content[:700],
                "feedback": block.feedback,
                "interactions": [
                    {
                        "type": item.type,
                        "mode": item.mode,
                        "user_note": item.user_note,
                        "strategist_reply": item.strategist_reply[:600],
                    }
                    for item in block.interactions
                ],
            }
        )
    hits = [block["id"] for block in blocks if block["feedback"] == "hit"]
    challenged = [block["id"] for block in blocks if block["feedback"] == "challenged"]
    resistances = sum(
        1 for block in blocks for item in block["interactions"] if item.get("mode") == "resistance"
    )
    misses = sum(1 for block in blocks for item in block["interactions"] if item.get("mode") == "model_miss")
    return json.dumps(
        {
            "strategist_note": dossier.strategist_note,
            "final_dossier_blocks": blocks,
            "reactions_summary": {
                "hit": hits,
                "challenged": challenged,
                "resistance_replies": resistances,
                "model_miss_replies": misses,
            },
        },
        ensure_ascii=False,
        separators=(",", ":"),
    )


def _memory_truth_payload(swarm: list[SwarmHypothesis]) -> str:
    """Иерархия правды Радара для Агента 5: основа памяти против отсечённого шума."""
    facts = dossier_plan.confirmed_factors(swarm)
    fact_ids = {h.id for h in facts}
    other_living = [h for h in swarm if h.status != "eliminated" and h.id not in fact_ids]
    payload = {
        "CONFIRMED_FACTORS": [
            {
                "id": h.id,
                "slice": h.slice,
                "title": h.title,
                "description": h.description[:300],
                "confidence": round(h.weight, 4),
                "status": h.status,
                "profile_anchor": h.profile_anchor,
            }
            for h in facts
        ],
        "confirmed_factor_ids": sorted(fact_ids),
        "EXCLUDED_HYPOTHESES": [
            {"id": h.id, "slice": h.slice, "title": h.title, "status": h.status}
            for h in swarm
            if h.status == "eliminated"
        ][:8],
        "OTHER_LIVING": [
            {"id": h.id, "slice": h.slice, "title": h.title, "confidence": round(h.weight, 4)}
            for h in sorted(other_living, key=lambda h: h.weight, reverse=True)[:4]
        ],
    }
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


def agent5_user_prompt(
    context: FinalContextPayload,
    profile: UserProfile,
    swarm: list[SwarmHypothesis],
    history: list[ProbeStep],
    diagnosis: DiagnosisSummary | None,
    dossier: Dossier | None,
    reconsolidation: bool = False,
    today: datetime | None = None,
    raw_query: str = "",
    funnel: ParadoxFunnel | None = None,
    strategy_space: StrategySpace | None = None,
) -> str:
    today = today or datetime.now()
    query_block = (
        "## ЗАПРОС ПОЛЬЗОВАТЕЛЯ (ДОСЛОВНО)\n"
        f"{raw_query.strip()[:1200]}\n\n"
        if raw_query.strip()
        else ""
    )
    diagnosis_payload = (
        diagnosis.model_dump(mode="json")
        if diagnosis is not None
        else {"status": "unknown", "reason": "воронка не остановлена", "winner_ids": [], "probes_used": len(history)}
    )
    repeat_note = (
        "ПРОФИЛЬ УЖЕ ОТКАЧЕН к состоянию до первого патча этой сессии. Верни ПОЛНЫЙ патч за всю сессию "
        "заново, иначе его изменения потеряются.\n\n"
        if reconsolidation
        else ""
    )
    return (
        "## РЕЖИМ\n\nmemory\n\n"
        f"{repeat_note}"
        f"{query_block}"
        "## ФИНАЛЬНЫЙ КОНТЕКСТ (JSON)\n"
        f"{json.dumps(context.model_dump(mode='json'), ensure_ascii=False, separators=(',', ':'))}\n\n"
        "## ПРОФИЛЬ ПОЛЬЗОВАТЕЛЯ (JSON)\n"
        f"{serialize_full_profile_for_llm(profile)}\n\n"
        "## АКТИВЫ И СУПЕРСИЛЫ (JSON): пятый слой памяти отдельным блоком\n"
        f"{_assets_memory_payload(profile)}\n"
        "## ПРОПУЩЕННЫЕ ПАРАМЕТРЫ (NOT_PROVIDED_BY_USER = неизвестность, НЕ ноль)\n"
        f"{not_provided_payload(context)}\n\n"
        "## ВСКРЫТЫЕ ИСТИНЫ ВОРОНКИ ПАРАДОКСОВ (synthesized_truths)\n"
        "Это объяснения из свободных ответов пользователя, а не новые гипотезы: фиксируй только то, "
        "что подтверждено его словами, и не дублируй уже существующие факты профиля.\n"
        f"{truths_payload(context)}\n\n"
        "## ВОРОНКА ПАРАДОКСОВ ЦЕЛИКОМ (JSON): доказательная база для памяти\n"
        "`VERBATIM_USER_FACT` — конкретные обстоятельства и факты реальности. Они идут в `life_nuances`, "
        "а не в `traits_and_cognitive`: черта не должна содержать предметную лексику кейса.\n"
        f"{paradox_funnel_payload(funnel)}\n\n"
        "## ИСТОЧНИКИ СИГНАЛА (JSON): чипс — грубый тег, свободный текст — факт и уточнение\n"
        f"{signal_sources_payload(context, history)}\n\n"
        f"## ПРАВИЛО УТОЧНЕНИЯ\n{SIGNAL_SOURCE_RULE}\n\n"
        "Пропуск калибровки нельзя консолидировать в факт: «подушки нет», «денег ноль», «срока нет» — "
        "это фантом, а не наблюдение. Факт из пропуска возможен только тогда, когда пользователь сам "
        "написал об этом словами в запросе или в свободных ответах.\n\n"
        "## РАДАР: ИЕРАРХИЯ ПРАВДЫ (JSON) — CONFIRMED_FACTORS это основа памяти, "
        "EXCLUDED_HYPOTHESES строго запрещены для любого вывода\n"
        f"{_memory_truth_payload(swarm)}\n\n"
        "## ИСТОРИЯ ЗОНДОВ (JSON)\n"
        f"{_dossier_history_payload(history)}\n\n"
        "## ДИАГНОСТИКА (JSON)\n"
        f"{json.dumps(diagnosis_payload, ensure_ascii=False, separators=(',', ':'))}\n\n"
        "## ФИНАЛЬНОЕ ДОСЬЕ И РЕАКЦИИ (JSON): final_dossier_blocks уже очищены, "
        "у блоков есть feedback hit/challenged\n"
        f"{_dossier_reactions_payload(dossier)}\n\n"
        "## ЭТАП 05: МАРШРУТЫ (JSON)\n"
        f"{_strategy_memory_payload(strategy_space)}\n"
        "## ДАТА\n"
        f"{today.date().isoformat()}\n\n"
        "## НАПОМИНАНИЕ\n"
        "Только операции над памятью, без пересказа сессии. Существующие id используй, новые не плоди: "
        "не более 1–2 новых черт и 1–3 новых фактов за сессию. В `traits_and_cognitive` — только "
        "кросс-ситуативные паттерны без предметной лексики кейса и без деталей одной ситуации; все "
        "конкретные обстоятельства идут в `life_nuances`. В каждой сессии ищи активы: доказанные "
        "навыки, отклик рынка в цифрах, выносливость и автономность, готовые договорённости и "
        "инфраструктуру. Актив без проверяемого доказательства запрещён: пустые комплименты и оценки "
        "личности отбрасываются кодом. `resistance_level` не указывай: его считает "
        "бэкенд по фактам сессии (споры и прямые отрицания), а не модель. Реакция `resistance` подтверждает "
        "защиту, `model_miss` — обновляет факт. `hit` — подтверждение, а не повод для новой записи. "
        "Устаревшее не удаляй без прямого факта.\n\n"
        "### Уточнение чипса — не искажение\n"
        "Если `VERBATIM_USER_FACT` уточняет ранний `APPROXIMATE_UI_CHIP` (в том числе «никакого сигнала» → "
        "«30 показов, 0 оплат»), это исправление неточности UI, а не когнитивное искажение и не занижение "
        "заслуг. Ни `trait_op`, ни `contradiction_op` из такого расхождения не создаются: только факт в "
        "`life_nuances` (`add`/`update_fact`).\n\n"
        "### Иерархия правды Радара\n"
        "В память и в `learnings_summary` попадают только выводы, согласующиеся с `CONFIRMED_FACTORS` и "
        "реальными действиями пользователя. Тезисы из `EXCLUDED_HYPOTHESES` запрещены целиком — даже как "
        "«снято, но похоже»: черта, противоречие, слепое пятно или строка резюме на их основе отбрасываются.\n\n"
        "### Противоречия и слепые пятна опциональны\n"
        "`contradiction_ops: []` и `blind_spot_ops: []` — нормальный результат. При рациональной дилемме, "
        "дефиците данных или 0% сопротивления противоречие не создаётся. Оно возможно только при "
        "объективном поведенческом разрыве: декларирует срочность, но за месяц нет ни одного проверяемого "
        "шага; либо на кнопке `[Оспорить]` уходит в отрицание (`resistance`). Слепое пятно — только `latent` "
        "без прямого подтверждения.\n\n"
        "### Парадоксы → факты реальности, а не черты\n"
        "Всё, что пользователь дословно сказал в воронке (`VERBATIM_USER_FACT`), — это обстоятельство "
        "его жизни: источник дохода, загрузка, обязательства, сроки, реакция близких. Такие факты идут "
        "только в `life_nuances`; в `traits_and_cognitive` они попадают лишь как кросс-ситуативный "
        "механизм без деталей кейса. Не пересказывай парадокс обратно и не выдавай его за новое открытие: "
        "ищи, что он меняет в уже известной картине.\n\n"
        "### Чистота черт\n"
        "`trait_ops: []` допустим: если нового кросс-ситуативного паттерна не проявилось, черту не выдумывай. "
        "Предметная лексика кейса в черте (найм, проект, воронка, реклама, клиент, оффер) — брак; такие "
        "формулировки переноси в `life_nuances` как факт реальности.\n\n"
        "Верни только JSON по схеме MemoryPatch."
    )
