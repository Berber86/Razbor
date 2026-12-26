"""Оркестрация Итерации 2: рой → зонд → ответ → детерминированный пересчёт → следующий зонд.

Здесь нет ни грамма «интеллекта»: логика вызова агентов живёт в ``swarm_generator`` и
``info_gain_selector``, арифметика — в ``weight_engine``. Этот модуль только связывает их
с файлом сессии, чтобы HTTP-слой оставался тонким.
"""

from __future__ import annotations

from .. import config, store
from ..schemas import (
    CalibrationAnswers,
    DiagnosisSummary,
    Dossier,
    FinalContextPayload,
    LLMRunInfo,
    LLMSettings,
    ProbeAnswer,
    ProbeStep,
    SessionFile,
    UserProfile,
)
from . import info_gain_selector, swarm_generator, weight_engine


class SwarmNotReady(RuntimeError):
    """Сессия ещё не прошла Шаг 1: нет final_context_payload."""


class SwarmAlreadyFinished(RuntimeError):
    """Воронка уже остановлена, новых зондов не будет."""


class ProbeNotFound(RuntimeError):
    """Нет активного зонда: ответ принимать не на что."""


class ProbeAnswerRejected(RuntimeError):
    """Ответ не соответствует текущему зонду."""

    def __init__(self, message: str, details: list[str] | None = None):
        super().__init__(message)
        self.details = details or []


def _context(session: SessionFile) -> FinalContextPayload:
    if session.final_context_payload is None:
        raise SwarmNotReady("Сначала заверши сборку контекста: без final_context_payload рой не из чего строить.")
    return session.final_context_payload


def init_swarm(
    session: SessionFile,
    profile: UserProfile,
    count: int,
    settings: LLMSettings | None = None,
) -> tuple[SessionFile, list[LLMRunInfo]]:
    """Агент 2 → рой, Агент 3 → зонд №1. Возвращает обновлённую сессию и метаданные вызовов."""
    context = _context(session)
    min_probes, max_probes = weight_engine.probe_limits(count)

    funnel = session.paradox_funnel
    swarm, run_generator, note = swarm_generator.generate(context, profile, count, settings, funnel)
    probe, run_probe = info_gain_selector.next_probe(context, swarm, [], 1, count, settings, funnel)

    session.hypotheses_count = count  # type: ignore[assignment]
    session.hypotheses_swarm = swarm
    session.current_probe = probe
    session.probes_history = []
    session.diagnosis_summary = None
    session.dossier = None  # новый рой — старое досье больше не актуально
    session.stage = "swarm_ready"

    store.touch(
        session,
        "swarm_generated",
        f"Агент 2 собрал рой из {count} гипотез по {weight_engine.per_slice(count)} на срез "
        f"({run_generator.mode}, {run_generator.model}, {run_generator.latency_ms} мс).",
    )
    if note:
        store.touch(session, "swarm_note", note[:400])
    store.touch(
        session,
        "probe_created",
        f"Зонд 1 ({probe.probe_type}) наводится на {len(probe.target_hypothesis_ids)} гипотез; "
        f"границы цикла: {min_probes}–{max_probes}.",
    )
    return session, [run_generator, run_probe]


def apply_probe_answer(
    session: SessionFile,
    profile: UserProfile,
    answer: ProbeAnswer,
    settings: LLMSettings | None = None,
) -> tuple[SessionFile, ProbeStep, str | None, list[LLMRunInfo]]:
    """Оценивает ответ, пересчитывает веса детерминированно и либо закрывает воронку, либо даёт новый зонд."""
    context = _context(session)
    if session.diagnosis_summary is not None:
        raise SwarmAlreadyFinished("Воронка уже остановлена: по этой сессии итог диагностики зафиксирован.")
    probe = session.current_probe
    if probe is None:
        raise ProbeNotFound("Активного зонда нет: сначала запусти рой (/swarm/init).")

    allowed = {option.id for option in probe.options}
    unknown = [oid for oid in answer.option_ids if oid not in allowed]
    if unknown:
        raise ProbeAnswerRejected(
            "Такого варианта нет в текущем зонде.",
            [f"Неизвестный вариант: {oid}" for oid in unknown] + [f"Допустимые: {', '.join(sorted(allowed))}"],
        )
    if not answer.option_ids and not answer.nothing_fits and not answer.free_text:
        raise ProbeAnswerRejected("Нужен ответ: выбери вариант, нажми «всё мимо» или напиши три слова.")

    count = session.hypotheses_count or len(session.hypotheses_swarm) or config.DEFAULT_HYPOTHESES_COUNT
    verdicts_output, run_eval, verdicts, guard_notes = info_gain_selector.evaluate_answer(
        context, probe, answer, session.hypotheses_swarm, settings, session.paradox_funnel
    )

    known_before = {h.id for h in session.hypotheses_swarm}
    swarm, updates = weight_engine.apply_verdicts(session.hypotheses_swarm, verdicts, count)

    # Мутация роя: новый эмпирический факт в свободном ответе может родить до двух новых версий.
    swarm, mutation_notes = info_gain_selector.apply_mutations(swarm, verdicts_output.mutated_hypotheses, answer)
    mutated_ids = [h.id for h in swarm if h.id not in known_before]

    step = ProbeStep(
        step=probe.step,
        probe=probe,
        answer=answer,
        read=verdicts_output.read.strip(),
        weight_updates=updates,
        mutated_ids=mutated_ids,
    )
    session.probes_history.append(step)
    if guard_notes:
        store.touch(
            session,
            "verdict_guard",
            "Правила карточек/развилки дочинили вердикты модели: " + "; ".join(guard_notes[:6]),
        )
    if mutated_ids:
        store.touch(
            session,
            "swarm_mutated",
            f"Мутация роя на зонде {probe.step}: " + "; ".join(mutation_notes[:4]),
        )
    probes_done = len(session.probes_history)
    session.hypotheses_swarm = swarm

    stop, status, reason = weight_engine.stop_decision(count, probes_done, swarm)
    runs = [run_eval]

    if stop:
        winners = weight_engine.mark_winners(swarm)
        session.diagnosis_summary = DiagnosisSummary(
            status=status or "max_probes_reached",
            winner_ids=winners,
            reason=reason,
            probes_used=probes_done,
            active_left=len(weight_engine.active(swarm)),
        )
        # досье создаётся в статусе pending: синтез Агента 4 запускается отдельным вызовом
        session.dossier = Dossier(status="pending")
        session.current_probe = None
        session.stage = "diagnosed"
        store.touch(
            session,
            "diagnosis_ready",
            f"Воронка остановлена после {probes_done} зондов ({status}): {reason} "
            f"Победители: {', '.join(winners) or '—'}.",
        )
        return session, step, reason, runs

    next_step = probes_done + 1
    next_probe, run_next = info_gain_selector.next_probe(
        context, swarm, session.probes_history, next_step, count, settings, session.paradox_funnel
    )
    session.current_probe = next_probe
    session.stage = "probing"
    runs.append(run_next)
    store.touch(
        session,
        "probe_created",
        f"Зонд {next_step} ({next_probe.probe_type}) наводится на {len(next_probe.target_hypothesis_ids)} гипотез.",
    )
    return session, step, None, runs


def calibration_hint(session: SessionFile) -> str:
    """Короткая сводка для событий: чем закончилась калибровка перед запуском роя."""
    answers: CalibrationAnswers | None = session.calibration_answers
    if answers is None:
        return "калибровка не проводилась"
    if answers.skipped:
        return "калибровка пропущена целиком"
    chosen = sum(len(v) for v in answers.selected_chips.values())
    return f"калибровка: {chosen} выборов, {len(answers.optional_answers)} открытых ответов"
