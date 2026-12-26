"""Детерминированный пересчёт весов роя.

LLM не считает дроби: она отдаёт только дискретный вердикт, а множители, нормализацию,
отсечение и условие остановки считает этот модуль. Поэтому воронка воспроизводима:
один и тот же набор ответов всегда даёт один и тот же Top-3.
"""

from __future__ import annotations

from ..schemas import SwarmHypothesis, SwarmHypothesisDraft, Verdict, WeightUpdate

# Вердикт → множитель веса. Контраст усилен фикс-итерацией 1:
# нейтральный ответ ничего не двигает, а жёсткие сигналы реально переворачивают распределение.
VERDICT_MULTIPLIERS: dict[Verdict, float] = {
    "refute_hard": 0.03,
    "refute_soft": 0.25,
    "neutral": 1.0,
    "support_soft": 2.5,
    "support_hard": 5.5,
}

ELIMINATION_NUMERATOR = 0.25  # порог отсечения = 0.25 / hypotheses_count (8 → 0.031, 16 → 0.0156, 32 → 0.0078)
MIN_ACTIVE_KEEP = 2  # предохранитель: минимум две живые гипотезы остаются всегда
STRONG_LEADER = 0.55  # вес лидера, при котором пора останавливаться
STRONG_TOP2 = 0.78  # суммарный вес двух лидеров
MIN_ACTIVE_EXIT = 2  # осталось столько активных — цикл бессмысленен
WINNERS_LIMIT = 3


def per_slice(count: int) -> int:
    return count // 4


def probe_limits(count: int) -> tuple[int, int]:
    """(минимум зондов, максимум зондов) для выбранного размера роя."""
    return (1, 3) if count == 8 else (2, 4)


def elimination_threshold(count: int) -> float:
    return ELIMINATION_NUMERATOR / count


def initial_weights(priorities: list[int]) -> list[float]:
    """Приоритеты 1..10 → стартовые вероятности, нормированные к 1.0."""
    clean = [max(1, min(10, p)) for p in priorities]
    total = float(sum(clean)) or 1.0
    return [p / total for p in clean]


def build_swarm(drafts: list[SwarmHypothesisDraft], count: int) -> list[SwarmHypothesis]:
    """Присваивает id H01…HN, считает стартовые веса. Сумма весов = 1.0."""
    weights = initial_weights([d.initial_priority for d in drafts])
    swarm: list[SwarmHypothesis] = []
    for index, (draft, weight) in enumerate(zip(drafts, weights), start=1):
        swarm.append(
            SwarmHypothesis(
                id=f"H{index:02d}",
                slice=draft.slice,
                title=draft.title.strip(),
                description=draft.description.strip(),
                weight=round(weight, 6),
                previous_weight=round(weight, 6),
                status="active",
                initial_priority=draft.initial_priority,
                profile_anchor=draft.profile_anchor,
            )
        )
    _normalize(swarm)
    return swarm


def normalize_weights(swarm: list[SwarmHypothesis]) -> list[SwarmHypothesis]:
    _normalize(swarm)
    return swarm


def active(swarm: list[SwarmHypothesis]) -> list[SwarmHypothesis]:
    return [h for h in swarm if h.status == "active"]


def sorted_by_weight(swarm: list[SwarmHypothesis], include_eliminated: bool = False) -> list[SwarmHypothesis]:
    items = swarm if include_eliminated else [h for h in swarm if h.status != "eliminated"]
    return sorted(items, key=lambda h: h.weight, reverse=True)


def apply_verdicts(
    swarm: list[SwarmHypothesis],
    verdicts: dict[str, Verdict],
    count: int,
) -> tuple[list[SwarmHypothesis], list[WeightUpdate]]:
    """Умножает веса по вердиктам, нормирует, отсекает слабых — и всё это детерминированно."""
    for hypothesis in swarm:
        hypothesis.previous_weight = hypothesis.weight

    living = active(swarm)
    known_ids = {h.id for h in living}
    applied: dict[str, Verdict] = {hid: v for hid, v in verdicts.items() if hid in known_ids}

    for hypothesis in living:
        multiplier = VERDICT_MULTIPLIERS[applied.get(hypothesis.id, "neutral")]
        hypothesis.weight = hypothesis.weight * multiplier

    _normalize(living)

    threshold = elimination_threshold(count)
    doomed = [h for h in living if h.weight < threshold]
    # предохранитель: воронке всегда нужны минимум две живые версии, иначе сравнивать нечего
    if living and len(living) - len(doomed) < MIN_ACTIVE_KEEP:
        keep = {h.id for h in sorted(living, key=lambda h: h.weight, reverse=True)[:MIN_ACTIVE_KEEP]}
        doomed = [h for h in doomed if h.id not in keep]

    eliminated_ids = {h.id for h in doomed}
    for hypothesis in doomed:
        hypothesis.status = "eliminated"
        hypothesis.weight = 0.0
    if doomed:
        _normalize([h for h in living if h.id not in eliminated_ids])

    updates: list[WeightUpdate] = []
    for hypothesis in swarm:
        if hypothesis.id not in known_ids:
            continue
        verdict = applied.get(hypothesis.id, "neutral")
        updates.append(
            WeightUpdate(
                hypothesis_id=hypothesis.id,
                verdict=verdict,
                multiplier=VERDICT_MULTIPLIERS[verdict],
                weight_before=round(hypothesis.previous_weight, 6),
                weight_after=round(hypothesis.weight, 6),
                eliminated=hypothesis.id in eliminated_ids,
            )
        )
    updates.sort(key=lambda u: u.weight_after, reverse=True)
    return swarm, updates


def stop_decision(
    count: int,
    probes_done: int,
    swarm: list[SwarmHypothesis],
) -> tuple[bool, str | None, str]:
    """Пора ли заканчивать воронку. Возвращает (стоп, статус, причина)."""
    min_probes, max_probes = probe_limits(count)
    living = sorted_by_weight(swarm)

    if probes_done >= max_probes:
        return True, "max_probes_reached", f"Достигнут максимум зондов для роя из {count}: {max_probes}."

    if probes_done < min_probes:
        return False, None, ""

    if not living:
        return True, "completed_early", "Активных гипотез не осталось: проверять больше нечего."

    leader = living[0]
    top2 = sum(h.weight for h in living[:2])
    if leader.weight >= STRONG_LEADER:
        return (
            True,
            "completed_early",
            f"Лидер {leader.id} набрал {leader.weight * 100:.0f}% — остальные версии не отыграют такой разрыв.",
        )
    if top2 >= STRONG_TOP2:
        return (
            True,
            "completed_early",
            f"Две верхние версии держат {top2 * 100:.0f}% массы — дальнейшее дробление ничего не даёт.",
        )
    if len(living) <= MIN_ACTIVE_EXIT:
        return (
            True,
            "completed_early",
            f"Осталось {len(living)} активных гипотез — воронка схлопнулась сама.",
        )
    return False, None, ""


def mark_winners(swarm: list[SwarmHypothesis], limit: int = WINNERS_LIMIT) -> list[str]:
    """Переводит верх роя в статус winner и возвращает их id."""
    # отсечённые не могут «победить» с нулевым весом — берём только живых
    leaders = [h for h in sorted_by_weight(swarm) if h.status != "eliminated"][:limit]
    for hypothesis in leaders:
        if hypothesis.status == "active":
            hypothesis.status = "winner"
    return [h.id for h in leaders]


def _normalize(swarm: list[SwarmHypothesis]) -> None:
    living = [h for h in swarm if h.status == "active"]
    total = sum(h.weight for h in living)
    if total <= 0:
        if not living:
            return
        share = 1.0 / len(living)
        for hypothesis in living:
            hypothesis.weight = round(share, 6)
        return
    for hypothesis in living:
        hypothesis.weight = round(hypothesis.weight / total, 6)
    # сумма активных весов обязана быть ровно 1.0: остаток округления отдаём лидеру
    residual = round(1.0 - sum(h.weight for h in living), 6)
    if residual:
        heaviest = max(living, key=lambda h: h.weight)
        heaviest.weight = round(heaviest.weight + residual, 6)
