"""Детерминированный пересчёт уверенности роя — независимые вероятности.

LLM не считает дроби: она отдаёт только дискретный вердикт, а множители, log-odds,
статусы, отсечение и условие остановки считает этот модуль. Поэтому воронка воспроизводима:
один и тот же набор ответов всегда даёт один и тот же радар.

Главное отличие архитектурного апгрейда 1/3: **сумма уверенностей больше не нормируется к 1.0**.
Каждая гипотеза — отдельный фактор со своей вероятностью 0..1, поэтому объективно верные
факты из «Реальности» и «Стратегии» не пожирают друг друга: несколько факторов могут быть
подтверждены одновременно.
"""

from __future__ import annotations

import re

from ..schemas import MutatedHypothesisDraft, SwarmHypothesis, SwarmHypothesisDraft, Verdict, WeightUpdate

# Вердикт → множитель шансов (odds). Контраст усилен: нейтральный ответ ничего не двигает,
# жёсткое подтверждение реально выводит фактор в confirmed.
VERDICT_MULTIPLIERS: dict[Verdict, float] = {
    "refute_hard": 0.04,
    "refute_soft": 0.22,
    "neutral": 1.0,
    "support_soft": 2.8,
    "support_hard": 6.0,
}

SUPPORT_VERDICTS: tuple[Verdict, ...] = ("support_soft", "support_hard")

# Границы вероятности: внутри log-odds держим p подальше от 0 и 1, чтобы множители не залипали.
ODDS_CLAMP_LOW = 0.02
ODDS_CLAMP_HIGH = 0.98
CONFIDENCE_FLOOR = 0.01
CONFIDENCE_CEILING = 0.99

# Статусы: ниже порога фактор опровергнут, выше — подтверждён.
# Порог отсечения намеренно высокий: 1–2 мягких опровержения или 1 жёсткое обязаны
# гарантированно выносить гипотезу из роя, иначе воронка не схлопывается.
ELIMINATION_THRESHOLD = 0.20
CONFIRMED_THRESHOLD = 0.72
# Зона неопределённости: именно её ширина решает, пора ли останавливать воронку.
UNCERTAIN_LOW = 0.25
UNCERTAIN_HIGH = 0.71
MAX_UNCERTAIN_TO_STOP = 2
# Досрочная остановка требует, чтобы воронка реально сработала: минимум 30% роя отсечено.
ELIMINATED_SHARE_TO_STOP = 0.30

# Стартовая уверенность: initial_priority 1..10 → 0.255..0.57.
# Короткая воронка зондов (1–2 шага) требует более высокого старта, чтобы один сильный
# ответ мог вывести фактор в confirmed, а один жёсткий отказ — в eliminated.
PRIORITY_BASE = 0.22
PRIORITY_STEP = 0.035
INITIAL_CONFIDENCE_LOW = 0.255
INITIAL_CONFIDENCE_HIGH = 0.57

# Мутации роя: 0–2 гипотезы за шаг, стартовая уверенность 0.65..0.75, не больше 6 за сессию.
MUTATION_START_CONFIDENCE = 0.65
MUTATION_CONFIDENCE_STEP = 0.05
MUTATIONS_PER_STEP = 2
MUTATIONS_PER_SESSION = 6

WINNERS_LIMIT: int | None = None


def probe_limits(count: int) -> tuple[int, int]:
    """(минимум зондов, максимум зондов) для выбранного размера роя.

    Квоты по категориям больше нет: размер роя задаёт только глубину проверки.
    6 гипотез — один–два зонда, 12 — два–три, 18 — два–четыре.
    """
    return {6: (1, 2), 12: (2, 3), 18: (2, 4)}.get(count, (2, 3))


def clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def initial_confidence(priority: int) -> float:
    """Приоритет Агента 2 (1..10) → стартовая уверенность 0.255..0.57. Без нормировки."""
    clean = max(1, min(10, priority))
    return round(clamp(PRIORITY_BASE + clean * PRIORITY_STEP, INITIAL_CONFIDENCE_LOW, INITIAL_CONFIDENCE_HIGH), 6)


def update_confidence(confidence: float, multiplier: float) -> float:
    """Байесовский log-odds: odds *= multiplier, обратно в вероятность, clamp 0.01..0.99."""
    p = clamp(confidence, ODDS_CLAMP_LOW, ODDS_CLAMP_HIGH)
    odds = p / (1.0 - p)
    new_odds = odds * multiplier
    new_p = new_odds / (1.0 + new_odds)
    return round(clamp(new_p, CONFIDENCE_FLOOR, CONFIDENCE_CEILING), 6)


def status_for_confidence(confidence: float) -> str:
    if confidence < ELIMINATION_THRESHOLD:
        return "eliminated"
    if confidence >= CONFIRMED_THRESHOLD:
        return "confirmed"
    return "active"


def build_swarm(drafts: list[SwarmHypothesisDraft], count: int) -> list[SwarmHypothesis]:
    """Присваивает id H01…HN и независимые стартовые уверенности. Сумма к 1.0 не приводится."""
    swarm: list[SwarmHypothesis] = []
    for index, draft in enumerate(drafts, start=1):
        confidence = initial_confidence(draft.initial_priority)
        swarm.append(
            SwarmHypothesis(
                id=f"H{index:02d}",
                slice=draft.slice,
                title=draft.title.strip(),
                description=draft.description.strip(),
                weight=confidence,
                previous_weight=confidence,
                status=status_for_confidence(confidence),
                initial_priority=draft.initial_priority,
                profile_anchor=draft.profile_anchor,
            )
        )
    return swarm


def normalize_weights(swarm: list[SwarmHypothesis]) -> list[SwarmHypothesis]:
    """Совместимость со старыми сессиями: раньше веса нормировались к 1.0. Теперь не трогаем."""
    return swarm


def active(swarm: list[SwarmHypothesis]) -> list[SwarmHypothesis]:
    """Только неподтверждённые живые гипотезы — зона неопределённости."""
    return [h for h in swarm if h.status == "active"]


def living(swarm: list[SwarmHypothesis]) -> list[SwarmHypothesis]:
    return [h for h in swarm if h.status != "eliminated"]


def confirmed(swarm: list[SwarmHypothesis]) -> list[SwarmHypothesis]:
    """Все подтверждённые факторы, сильные первыми. Их может быть много и в разных срезах."""
    return sorted(
        (h for h in swarm if h.status in ("confirmed", "winner")),
        key=lambda h: h.weight,
        reverse=True,
    )


def sorted_by_weight(swarm: list[SwarmHypothesis], include_eliminated: bool = False) -> list[SwarmHypothesis]:
    items = swarm if include_eliminated else [h for h in swarm if h.status != "eliminated"]
    return sorted(items, key=lambda h: h.weight, reverse=True)


def apply_verdicts(
    swarm: list[SwarmHypothesis],
    verdicts: dict[str, Verdict],
    count: int | None = None,
) -> tuple[list[SwarmHypothesis], list[WeightUpdate]]:
    """Независимо обновляет уверенность каждого фактора по log-odds.

    ``count`` оставлен для совместимости с прежним API: порог отсечения больше не зависит
    от размера роя — он абсолютный (``confidence < 0.20``).
    """
    for hypothesis in swarm:
        hypothesis.previous_weight = hypothesis.weight

    known = {h.id for h in swarm}
    applied = {hid: v for hid, v in verdicts.items() if hid in known}
    before_status = {h.id: h.status for h in swarm}

    for hypothesis in swarm:
        verdict = applied.get(hypothesis.id, "neutral")
        was_eliminated = before_status[hypothesis.id] == "eliminated"
        if was_eliminated and verdict not in SUPPORT_VERDICTS:
            # вычеркнутая гипотеза не двигается и не обнуляется: её уверенность нужна для реабилитации
            continue
        if was_eliminated:
            # Новый факт в пользу вычеркнутой версии — это свежее свидетельство, а не продолжение
            # старого приговора: возвращаем её хотя бы на стартовый prior, иначе ×0.04 не отыграть.
            hypothesis.weight = max(hypothesis.weight, INITIAL_CONFIDENCE_LOW)
        hypothesis.weight = update_confidence(hypothesis.weight, VERDICT_MULTIPLIERS[verdict])
        new_status = status_for_confidence(hypothesis.weight)
        if hypothesis.is_mutated and verdict == "neutral" and before_status[hypothesis.id] == "active":
            # мутация родилась из факта, но сама ещё не проверена: без сигнала не становится confirmed
            new_status = "active"
        hypothesis.status = new_status  # type: ignore[assignment]

    updates: list[WeightUpdate] = []
    for hypothesis in swarm:
        verdict = applied.get(hypothesis.id, "neutral")
        eliminated_now = hypothesis.status == "eliminated"
        changed = (
            hypothesis.previous_weight != hypothesis.weight
            or before_status[hypothesis.id] != hypothesis.status
        )
        if not changed:
            # уверенность и статус не сдвинулись — в лог шага не попадает
            continue
        updates.append(
            WeightUpdate(
                hypothesis_id=hypothesis.id,
                verdict=verdict,
                multiplier=VERDICT_MULTIPLIERS[verdict],
                weight_before=round(hypothesis.previous_weight, 6),
                weight_after=round(hypothesis.weight, 6),
                eliminated=eliminated_now,
            )
        )
    updates.sort(key=lambda u: u.weight_after, reverse=True)
    return swarm, updates


def next_hypothesis_id(swarm: list[SwarmHypothesis]) -> str:
    numbers = [int(h.id[1:]) for h in swarm if h.id[1:].isdigit()]
    return f"H{(max(numbers) + 1 if numbers else 1):02d}"


_TITLE_NOISE_RE = re.compile(r"[^0-9a-zа-яё]+")


def _title_stems(title: str) -> set[str]:
    return {word[:5] for word in _TITLE_NOISE_RE.sub(" ", title.lower()).split() if len(word) > 2}


def _expanded_title(title: str, description: str) -> str:
    """Мутация тоже читается без клика: 10–30 слов, механизм → следствие."""
    words = f"{title}. {description}".split()
    if len(words) > 30:
        words = words[:30]
    if len(words) < 10:
        words.extend("и это удерживает текущий тупик, пока механизм приносит скрытую выгоду".split())
    return " ".join(words[:30]).strip(" ,;:—-")[:360] or title[:360]


def add_mutations(
    swarm: list[SwarmHypothesis],
    drafts: list[MutatedHypothesisDraft],
    count: int | None = None,
    limit: int = MUTATIONS_PER_STEP,
) -> tuple[list[SwarmHypothesis], list[str]]:
    """Добавляет гипотезы, рождённые новым фактом. Возвращает рой и заметки для лога.

    ``limit`` = 2 для обычной мутации Агента 3 и до 4 для восстановления после «всё мимо».
    Дубли отбрасываются: мутация обязана объяснять новую картину, а не пересказывать старую версию.
    """
    if not drafts:
        return swarm, []

    existing = sum(1 for h in swarm if h.is_mutated)
    room = max(0, MUTATIONS_PER_SESSION - existing)
    if room <= 0:
        return swarm, ["лимит мутаций за сессию исчерпан — новые версии не добавлены"]

    notes: list[str] = []
    taken = [_title_stems(h.title) for h in swarm]
    added = 0
    for draft in drafts[: min(max(1, limit), room)]:
        stems = _title_stems(draft.title)
        if len(stems) < 2:
            notes.append(f"мутация «{draft.title[:40]}» отброшена: формулировка слишком короткая")
            continue
        if any(len(stems & other) >= 3 for other in taken):
            notes.append(f"мутация «{draft.title[:40]}» отброшена: дублирует уже существующую версию")
            continue
        title = _expanded_title(draft.title, draft.description)
        confidence = round(MUTATION_START_CONFIDENCE + MUTATION_CONFIDENCE_STEP * added, 6)
        hypothesis = SwarmHypothesis(
            id=next_hypothesis_id(swarm),
            slice=draft.slice,
            title=title,
            description=draft.description.strip()[:600],
            weight=confidence,
            previous_weight=confidence,
            status="active",  # новая версия ещё не проверена зондом: confirmed только после сигнала
            initial_priority=8,
            profile_anchor=None,
            is_mutated=True,
        )
        swarm.append(hypothesis)
        taken.append(stems)
        added += 1
        notes.append(
            f"{hypothesis.id}: мутация под новый факт — «{hypothesis.title}» "
            f"({hypothesis.slice}, старт {confidence * 100:.0f}%)"
        )
    return swarm, notes


def stop_decision(
    count: int,
    probes_done: int,
    swarm: list[SwarmHypothesis],
) -> tuple[bool, str | None, str]:
    """Пора ли заканчивать воронку. Возвращает (стоп, статус, причина).

    Правило: минимум зондов пройден, в серой зоне (0.25..0.71) осталось не больше двух живых
    гипотез, и при этом отсечено минимум 30% роя — иначе воронка ещё не работала.
    """
    min_probes, max_probes = probe_limits(count)
    confirmed_now = confirmed(swarm)
    uncertain = [h for h in active(swarm) if UNCERTAIN_LOW <= h.weight <= UNCERTAIN_HIGH]
    alive = living(swarm)

    if probes_done >= max_probes:
        return True, "max_probes_reached", (
            f"Достигнут максимум зондов для роя из {count}: {max_probes}. "
            f"Подтверждено факторов: {len(confirmed_now)}, в зоне неопределённости осталось {len(uncertain)}."
        )

    if probes_done < min_probes:
        return False, None, ""

    if not alive:
        return True, "completed_early", "Все гипотезы отсечены: проверять больше нечего."

    eliminated_share = 1 - len(alive) / len(swarm) if swarm else 0.0
    if len(uncertain) <= MAX_UNCERTAIN_TO_STOP and eliminated_share >= ELIMINATED_SHARE_TO_STOP:
        return (
            True,
            "completed_early",
            f"Радар сошёлся: отсечено {eliminated_share * 100:.0f}% роя "
            f"({len(swarm) - len(alive)} шт.), подтверждено {len(confirmed_now)} факторов, "
            f"в серой зоне (0.25–0.71) осталось {len(uncertain)} — новые зонды не изменят картину.",
        )

    return False, None, ""


def mark_winners(swarm: list[SwarmHypothesis], limit: int | None = WINNERS_LIMIT) -> list[str]:
    """Возвращает id всех подтверждённых факторов — без искусственного Top-3."""
    leaders = confirmed(swarm)
    if limit is not None:
        leaders = leaders[:limit]
    return [h.id for h in leaders]
