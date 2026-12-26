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
    StrategySpace,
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
    probe, run_probe = info_gain_selector.next_probe(context, swarm, [], 1, count, settings, funnel, profile)

    session.hypotheses_count = count  # type: ignore[assignment]
    session.hypotheses_swarm = swarm
    session.current_probe = probe
    session.probes_history = []
    session.diagnosis_summary = None
    session.strategy_space = None  # новый рой — старое пространство решений больше не актуально
    session.dossier = None  # новый рой — старое досье больше не актуально
    session.stage = "swarm_ready"

    store.touch(
        session,
        "swarm_generated",
        f"Агент 2 собрал безквотный рой из {len(swarm)} гипотез по шести категориям "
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


def _close_funnel(
    session: SessionFile,
    swarm,
    step: ProbeStep,
    probes_done: int,
    status: str | None,
    reason: str,
    runs: list[LLMRunInfo],
) -> tuple[SessionFile, ProbeStep, str | None, list[LLMRunInfo]]:
    winners = weight_engine.mark_winners(swarm)
    session.diagnosis_summary = DiagnosisSummary(
        status=status or "max_probes_reached",  # type: ignore[arg-type]
        winner_ids=winners,
        reason=reason,
        probes_used=probes_done,
        active_left=len(weight_engine.active(swarm)),
    )
    session.dossier = Dossier(status="pending")
    # маршруты ещё не построены: это явное состояние, а не отсутствие поля
    session.strategy_space = StrategySpace(status="pending")
    session.current_probe = None
    session.stage = "diagnosed"
    store.touch(
        session,
        "diagnosis_ready",
        f"Воронка остановлена после {probes_done} зондов ({status}): {reason} "
        f"Победители: {', '.join(winners) or '—'}.",
    )
    return session, step, reason, runs


def apply_probe_answer(
    session: SessionFile,
    profile: UserProfile,
    answer: ProbeAnswer,
    settings: LLMSettings | None = None,
) -> tuple[SessionFile, ProbeStep, str | None, list[LLMRunInfo]]:
    """Оценивает ответ, пересчитывает веса детерминированно и либо закрывает воронку, либо даёт новый зонд.

    «Всё мимо» — отдельная ветка: это промах карточек модели. Без развёрнутого текста
    воронка не останавливается правилом «0 гипотез»; вместо этого задаётся один
    короткий уточняющий вопрос, затем рой пересобирается 2–4 свежими гипотезами.
    """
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
    _, max_probes = weight_engine.probe_limits(count)
    probes_before = len(session.probes_history)

    # Уточнение после промаха: ответ пользователя — дословный факт, а не вердикт по старым карточкам.
    if probe.probe_type == "clarify_miss":
        text = answer.free_text.strip()
        if len(text) < 3:
            raise ProbeAnswerRejected(
                "Нужна одна короткая фраза: в чём на самом деле обрывается ситуация.",
                ["Карточки прошли мимо — без текста не из чего собирать новые гипотезы."],
            )
        step = ProbeStep(
            step=probe.step,
            probe=probe,
            answer=answer,
            read="Уточнение после промаха карточек принято как дословный факт.",
            model_miss=True,
            recovery="clarify",
        )
        session.probes_history.append(step)
        known_before_recovery = {h.id for h in session.hypotheses_swarm}
        swarm, recovery, run_recovery, recovery_notes = info_gain_selector.recover_from_miss(
            context,
            profile,
            session.hypotheses_swarm,
            session.probes_history,
            probe,
            text,
            settings,
            session.paradox_funnel,
        )
        step.read = recovery.read.strip()
        step.mutated_ids = [h.id for h in swarm if h.id not in known_before_recovery]
        session.hypotheses_swarm = swarm
        probes_done = len(session.probes_history)
        runs = [run_recovery]

        store.touch(
            session,
            "model_miss",
            f"Зонд {probe.step}: «всё мимо» + пояснение. Это промах карточек модели, не сопротивление. "
            f"Восстановлено гипотез: {len(step.mutated_ids)}; {recovery.next_focus or ''}".strip(),
        )
        if recovery_notes:
            store.touch(session, "swarm_recovered", "; ".join(recovery_notes[:5]))

        # Восстановление не закрывает воронку по правилу «мало неопределённых»:
        # оно обязано дать следующий ортогональный зонд, иначе мутация остаётся непроверенной.
        if probes_done >= max_probes:
            reason = (
                f"Достигнут максимум зондов для роя из {count}: {max_probes}. "
                "Рой пересобран после промаха карточек, но новый зонд уже за границей цикла."
            )
            return _close_funnel(session, swarm, step, probes_done, "max_probes_reached", reason, runs)

        next_probe, run_next = info_gain_selector.next_probe(
            context,
            swarm,
            session.probes_history,
            probes_done + 1,
            count,
            settings,
            session.paradox_funnel,
            profile,
        )
        session.current_probe = next_probe
        session.stage = "probing"
        runs.append(run_next)
        store.touch(
            session,
            "probe_created",
            f"Зонд {probes_done + 1} ({next_probe.probe_type}) после восстановления роя наводится на "
            f"{len(next_probe.target_hypothesis_ids)} гипотез.",
        )
        return session, step, None, runs

    is_miss_all = info_gain_selector.is_miss_all(probe, answer)
    explained = info_gain_selector.miss_is_explained(answer)

    # «Всё мимо» без текста: не оцениваем карточки как сопротивление и не останавливаем воронку.
    if is_miss_all and not explained:
        can_clarify = probes_before + 1 < max_probes
        step = ProbeStep(
            step=probe.step,
            probe=probe,
            answer=answer,
            read=(
                "Карточки модели прошли мимо: пользователь не выбрал ни одну и не дал пояснения. "
                "Это промах модели, а не доказательство защиты."
            ),
            model_miss=True,
            recovery="clarify" if can_clarify else "none",
        )
        session.probes_history.append(step)
        probes_done = len(session.probes_history)
        store.touch(
            session,
            "model_miss",
            f"Зонд {probe.step}: «всё мимо» без пояснения → model_miss, не сопротивление. "
            + ("Запрошено уточнение." if can_clarify else "Достигнут максимум зондов."),
        )
        if not can_clarify:
            reason = (
                f"Достигнут максимум зондов для роя из {count}: {max_probes}. "
                "Карточки прошли мимо без пояснения — это промах модели, а не 0 гипотез у пользователя."
            )
            return _close_funnel(session, session.hypotheses_swarm, step, probes_done, "max_probes_reached", reason, [])
        session.current_probe = info_gain_selector.clarify_miss_probe(probes_done + 1, session.hypotheses_swarm)
        session.stage = "probing"
        store.touch(session, "probe_created", "Уточняющий зонд после промаха карточек: где на самом деле обрывается ситуация.")
        return session, step, None, []

    verdicts_output, run_eval, verdicts, guard_notes = info_gain_selector.evaluate_answer(
        context, probe, answer, session.hypotheses_swarm, settings, session.paradox_funnel, profile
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
        model_miss=is_miss_all,
    )
    session.probes_history.append(step)
    if is_miss_all:
        store.touch(
            session,
            "model_miss",
            f"Зонд {probe.step}: «всё мимо» с пояснением. Это model_miss, не сопротивление; "
            "вердикты относятся к карточкам, а не к пользователю.",
        )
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

    # Промах модели не должен закрывать воронку как «все гипотезы отсечены».
    # Если живых не осталось, пересобираем рой из пояснения, а не выносим ложный итог.
    if is_miss_all and not weight_engine.living(swarm) and probes_done < max_probes:
        known_before_recovery = {h.id for h in swarm}
        swarm, recovery, run_recovery, recovery_notes = info_gain_selector.recover_from_miss(
            context,
            profile,
            swarm,
            session.probes_history,
            probe,
            answer.free_text,
            settings,
            session.paradox_funnel,
        )
        recovered_ids = [h.id for h in swarm if h.id not in known_before_recovery]
        step.recovery = "mutation"
        step.mutated_ids = sorted(set(step.mutated_ids) | set(recovered_ids))
        step.read = recovery.read.strip()
        session.hypotheses_swarm = swarm
        store.touch(
            session,
            "swarm_recovered",
            f"После промаха карточек рой пересобран: {len(recovered_ids)} свежих гипотез. "
            + (recovery.next_focus or ""),
        )
        if recovery_notes:
            store.touch(session, "swarm_mutation", "; ".join(recovery_notes[:5]))
        next_probe, run_next = info_gain_selector.next_probe(
            context,
            swarm,
            session.probes_history,
            probes_done + 1,
            count,
            settings,
            session.paradox_funnel,
            profile,
        )
        session.current_probe = next_probe
        session.stage = "probing"
        store.touch(
            session,
            "probe_created",
            f"Зонд {probes_done + 1} ({next_probe.probe_type}) после восстановления роя наводится на "
            f"{len(next_probe.target_hypothesis_ids)} гипотез.",
        )
        return session, step, None, [run_eval, run_recovery, run_next]

    session.hypotheses_swarm = swarm
    stop, status, reason = weight_engine.stop_decision(count, probes_done, swarm)
    runs = [run_eval]

    if stop:
        if is_miss_all and not weight_engine.living(swarm):
            reason = (
                f"Достигнут максимум зондов для роя из {count}: {max_probes}. "
                "Карточки прошли мимо с пояснением — это model_miss, а не сопротивление пользователя."
            )
            status = "max_probes_reached"
        return _close_funnel(session, swarm, step, probes_done, status, reason or "", runs)

    next_probe, run_next = info_gain_selector.next_probe(
        context,
        swarm,
        session.probes_history,
        probes_done + 1,
        count,
        settings,
        session.paradox_funnel,
        profile,
    )
    session.current_probe = next_probe
    session.stage = "probing"
    runs.append(run_next)
    store.touch(
        session,
        "probe_created",
        f"Зонд {probes_done + 1} ({next_probe.probe_type}) наводится на {len(next_probe.target_hypothesis_ids)} гипотез.",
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
