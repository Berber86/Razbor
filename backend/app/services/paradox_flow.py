"""Воронка парадоксов: state machine 3×5 → 2×4 → 1×3 между калибровкой и роем.

Здесь нет «творчества»: раунды генерирует ``paradox_investigator``, а модуль хранит
состояние в ``SessionFile.paradox_funnel``, проверяет ответы, разделяет сигналы
(чекбокс — APPROXIMATE_UI_CHIP, свободный текст — VERBATIM_USER_FACT) и переносит
вскрытые истины в ``final_context_payload`` для роя, досье и памяти.
"""

from __future__ import annotations

import re

from .. import store
from ..schemas import (
    PARADOX_ROUND_SIZES,
    ConstraintEntry,
    FinalContextPayload,
    LLMRunInfo,
    LLMSettings,
    ParadoxAnswerInput,
    ParadoxFunnel,
    ParadoxRound,
    SessionFile,
    UserProfile,
)
from . import paradox_investigator

STATUS_BY_ROUND = {1: "round_1", 2: "round_2", 3: "round_3"}


class ParadoxNotReady(RuntimeError):
    """Калибровка ещё не собрала контекст — воронку не из чего строить."""


class ParadoxAlreadyFinished(RuntimeError):
    """Воронка уже завершена: повторная отправка ответов не имеет смысла."""


class ParadoxRoundRejected(ValueError):
    """Ответы не соответствуют текущему раунду."""

    def __init__(self, message: str, details: list[str] | None = None):
        super().__init__(message)
        self.details = details or []


def _slug(text: str, fallback: str) -> str:
    latin = re.sub(r"[^a-z0-9_]+", "_", text.lower()).strip("_")
    return (latin or fallback)[:40]


def _round_by_number(funnel: ParadoxFunnel, number: int) -> ParadoxRound | None:
    return next((item for item in funnel.rounds if item.round_number == number), None)


def _history(funnel: ParadoxFunnel) -> list[ParadoxRound]:
    return list(funnel.rounds)


def _apply_answers(
    round_item: ParadoxRound,
    answers: list[ParadoxAnswerInput],
) -> int:
    by_id = {item.id: item for item in round_item.paradoxes}
    errors: list[str] = []
    seen: set[str] = set()
    filled = 0
    for answer in answers:
        if answer.paradox_id in seen:
            errors.append(f"парадокс {answer.paradox_id}: ответ пришёл дважды")
            continue
        seen.add(answer.paradox_id)
        target = by_id.get(answer.paradox_id)
        if target is None:
            errors.append(f"парадокс {answer.paradox_id} не входит в текущий раунд")
            continue
        unknown = [option for option in answer.selected_options if option not in target.options]
        if unknown:
            errors.append(
                f"парадокс {answer.paradox_id}: неизвестные варианты {unknown}; "
                f"допустимо {target.options}"
            )
            continue
        if len(set(answer.selected_options)) != len(answer.selected_options):
            errors.append(f"парадокс {answer.paradox_id}: повторяющиеся варианты")
            continue
        free_text = answer.free_text.strip() or None
        if free_text is not None and len(free_text) < 2:
            free_text = None
        target.selected_options = list(dict.fromkeys(answer.selected_options))
        target.free_text = free_text
        if target.selected_options or target.free_text:
            filled += 1
    if errors:
        raise ParadoxRoundRejected("Ответы не соответствуют текущему раунду.", errors)
    return filled


def _merge_facts(
    context: FinalContextPayload,
    facts: list[paradox_investigator.ParadoxFactDraft],
) -> list[ConstraintEntry]:
    """Новые твёрдые факты из свободного текста — в рамку реальности, без дублей."""
    known = {
        (entry.parameter.strip().lower(), " ".join(entry.answers).strip().lower())
        for entry in context.verified_constraints
    }
    added: list[ConstraintEntry] = []
    used_ids = {entry.parameter_id for entry in context.verified_constraints if entry.parameter_id}
    for fact in facts:
        key = (fact.parameter.strip().lower(), fact.answer.strip().lower())
        if key in known:
            continue
        base_id = f"paradox_{_slug(fact.parameter, f'fact_{len(added) + 1}')}"
        parameter_id = base_id
        suffix = 2
        while parameter_id in used_ids:
            parameter_id = f"{base_id}_{suffix}"
            suffix += 1
        used_ids.add(parameter_id)
        entry = ConstraintEntry(
            parameter=fact.parameter,
            parameter_id=parameter_id,
            answers=[fact.answer],
            source="calibration",
            signal_source="VERBATIM_USER_FACT",
            note="Вскрыто в свободном ответе на парадокс.",
        )
        added.append(entry)
        known.add(key)
    return added


def _finish(
    session: SessionFile,
    funnel: ParadoxFunnel,
    profile: UserProfile,
    settings: LLMSettings | None,
    skipped: bool,
) -> list[LLMRunInfo]:
    context = session.final_context_payload
    if context is None:
        raise ParadoxNotReady("Нет final_context_payload: сначала пройди калибровку.")
    draft, run_synthesis = paradox_investigator.synthesize(
        context, profile, _history(funnel), skipped=skipped, settings=settings
    )
    funnel.synthesized_truths = list(draft.synthesized_truths)
    funnel.status = "skipped" if skipped else "completed"

    facts = _merge_facts(context, draft.new_verified_constraints)
    truths: list[str] = []
    for truth in draft.synthesized_truths:
        if truth not in truths:
            truths.append(truth)
    # Закрытый факт — тоже установленное объяснение: он обязан дойти до роя и досье.
    for item in draft.resolved_anomalies:
        if item.resolved_fact not in truths and len(truths) < 5:
            truths.append(item.resolved_fact)

    resolved_ids = {item.id for item in draft.resolved_anomalies}
    open_anomalies = [item for item in context.structural_anomalies if item.id not in resolved_ids]
    known_open_ids = {item.id for item in open_anomalies}
    for item in draft.new_open_anomalies:
        if item.id not in known_open_ids:
            open_anomalies.append(item)
            known_open_ids.add(item.id)

    funnel.resolved_anomalies = list(draft.resolved_anomalies)
    updated = context.model_copy(
        update={
            "verified_constraints": [*context.verified_constraints, *facts],
            "synthesized_truths": truths,
            "structural_anomalies": open_anomalies,
            "resolved_anomalies": list(draft.resolved_anomalies),
        }
    )
    session.final_context_payload = updated
    session.paradox_funnel = funnel
    session.stage = "paradox_ready"

    rounds_done = len(funnel.rounds)
    store.touch(
        session,
        "paradox_completed" if not skipped else "paradox_skipped",
        f"Раундов пройдено: {rounds_done}; вскрытых истин: {len(truths)}; "
        f"новых фактов из свободного текста (VERBATIM_USER_FACT): {len(facts)}; "
        f"закрыто аномалий: {len(draft.resolved_anomalies)}; осталось открытых: {len(open_anomalies)}."
        + (" Пользователь досрочно остановил воронку." if skipped else ""),
    )
    return [run_synthesis]


def init_funnel(
    session: SessionFile,
    profile: UserProfile,
    settings: LLMSettings | None = None,
) -> tuple[SessionFile, list[LLMRunInfo]]:
    """Первый раунд 3×5; повторный вызов отдаёт уже созданный раунд без нового LLM-вызова."""
    context = session.final_context_payload
    if context is None:
        raise ParadoxNotReady("Калибровка ещё не собрана: сначала вызови /calibrate.")
    if session.paradox_funnel is not None:
        funnel = session.paradox_funnel
        if funnel.status in {"round_1", "round_2", "round_3", "completed", "skipped"}:
            return session, []
        funnel = ParadoxFunnel(status="pending", current_round=1, rounds=[], synthesized_truths=[])
    else:
        funnel = ParadoxFunnel(status="pending", current_round=1, rounds=[], synthesized_truths=[])

    round_item, run = paradox_investigator.generate_round(context, profile, 1, [], settings)
    funnel.rounds = [round_item]
    funnel.current_round = 1
    funnel.status = "round_1"
    session.paradox_funnel = funnel
    session.stage = "paradox_in_progress"
    store.touch(
        session,
        "paradox_round_generated",
        f"Раунд 1 «{round_item.title}»: {len(round_item.paradoxes)} парадокса × "
        f"{len(round_item.paradoxes[0].options)} механизмов.",
    )
    return session, [run]


def submit_round(
    session: SessionFile,
    profile: UserProfile,
    answers: list[ParadoxAnswerInput],
    skip_remaining: bool,
    settings: LLMSettings | None = None,
) -> tuple[SessionFile, list[LLMRunInfo]]:
    """Принять ответы, сгенерировать следующий раунд или закрыть воронку синтезом."""
    funnel = session.paradox_funnel
    if funnel is None or funnel.status == "pending":
        raise ParadoxNotReady("Воронка парадоксов не запущена: сначала /paradox/init.")
    if funnel.status in {"completed", "skipped"}:
        raise ParadoxAlreadyFinished("Воронка уже завершена: истины переданы дальше.")

    number = int(funnel.current_round)
    current = _round_by_number(funnel, number)
    if current is None:
        raise ParadoxNotReady("Текущий раунд потерян: перезапусти /paradox/init.")

    filled = _apply_answers(current, answers)
    free_texts = sum(1 for item in current.paradoxes if item.free_text)
    store.touch(
        session,
        "paradox_round_submitted",
        f"Раунд {number}: ответов с сигналом {filled}; свободных ответов (VERBATIM_USER_FACT) {free_texts}; "
        f"чекбоксы помечены APPROXIMATE_UI_CHIP.",
    )

    if not skip_remaining and number < 3:
        next_number = number + 1
        round_item, run = paradox_investigator.generate_round(
            session.final_context_payload,  # type: ignore[arg-type]
            profile,
            next_number,
            _history(funnel),
            settings,
        )
        expected_paradoxes, expected_options = PARADOX_ROUND_SIZES[next_number]
        funnel.rounds = [*funnel.rounds, round_item]
        funnel.current_round = next_number  # type: ignore[assignment]
        funnel.status = STATUS_BY_ROUND[next_number]  # type: ignore[assignment]
        session.paradox_funnel = funnel
        session.stage = "paradox_in_progress"
        store.touch(
            session,
            "paradox_round_generated",
            f"Раунд {next_number} «{round_item.title}»: {expected_paradoxes} парадокса × "
            f"{expected_options} механизмов; учтён свободный текст прошлого раунда.",
        )
        return session, [run]

    runs = _finish(session, funnel, profile, settings, skipped=skip_remaining)
    return session, runs
