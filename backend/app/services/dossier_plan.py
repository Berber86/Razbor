"""План блоков досье и иерархия правды Радара (апгрейд 2/3).

Здесь нет вызова LLM: модуль детерминированно решает, какие блоки досье вообще нужны,
кого считать подтверждённым фактором и как перевести технические ссылки в человеческие ярлыки.

Три правила:

* **Иерархия правды.** Основой диагноза служат только подтверждённые факторы Радара
  (``confirmed``, а если таких нет — живые с ``confidence >= 0.55``). Снятые версии в досье
  не существуют.
* **Адаптивные блоки.** ``verdict``, ``reality_vs_strategy`` и ``leverage_action`` обязательны.
  Психологические блоки появляются только при сигнале в своём срезе: иначе модель выдумывает драму.
  Смена рамки живёт внутри ``verdict`` и не дублируется отдельным блоком. Если подтверждённого
  скрытого переноса нет, четвёртый блок — прикладной ``failure_modes``: где сломается рычаг.
* **Физика ограничений.** Нулевой доход при аренде и иждивенцах — блокер, а не «катастрофизация»:
  досье обязано снять основной вопрос с повестки и направить рычаг на пробитие блокера.
* **Человеческие ссылки.** ``evidence_refs`` — короткие ярлыки на русском, а не технические ключи
  вида ``калибровка.demand_signal`` или ``гипотеза.H03``.
"""

from __future__ import annotations

import re

from ..schemas import (
    DossierBlockId,
    FinalContextPayload,
    ProbeStep,
    StrategySpace,
    StructuralAnomaly,
    SwarmHypothesis,
    UserProfile,
)
from . import risk_boundary
from .structural_detector import INCOME_ZERO_RE, OBLIGATIONS_RE

# Порог «срез реально сработал»: ниже него психологический блок не генерируется.
SLICE_SIGNAL_THRESHOLD = 0.55
# Если ни одна гипотеза не дошла до confirmed, опорой становится верх роя с этой уверенностью.
FALLBACK_FACT_CONFIDENCE = 0.55

MANDATORY_BLOCKS: tuple[DossierBlockId, ...] = ("verdict", "reality_vs_strategy", "leverage_action")

ROOT_SLICE = "root_reframing"
# Аномалии, которые переворачивают постановку вопроса, а не являются деталью.
ROOT_ANOMALY_KINDS = {"unexplained_survival", "abstract_plan", "broken_foundation", "missing_root"}
RUNWAY_LOW_RE = re.compile(
    # «на 0 месяцев», «ноль месяцев запаса» — ноль именно как единица срока, а не цифра внутри суммы
    r"(?:подушк|запас|резерв|накоплен)\w*[^.;]{0,30}?\b(?:0|ноль)\s*(?:месяц|мес)\w*"
    r"|(?:подушк|запас|резерв|накоплен)\w*[^.;]{0,30}(?:\bнет\b|отсутству|меньше\s+месяц|<\s*1|до\s+месяц)"
    r"|\b(?:0|ноль)\s*(?:месяц|мес)\w*[^.;]{0,25}(?:подушк|запас|резерв)",
    re.IGNORECASE,
)
BLOCKER_WEEKS = 6
BLOCKER_RETURN_THRESHOLD = (
    "когда появится подтверждённый доход, покрывающий базовые расходы, и запас хотя бы на 1 месяц"
)


def root_anomaly(context: FinalContextPayload | None) -> StructuralAnomaly | None:
    """Самая тяжёлая неразрешённая аномалия: она и есть настоящий узел."""
    if context is None:
        return None
    ranked = sorted(
        (item for item in context.structural_anomalies if item.kind in ROOT_ANOMALY_KINDS),
        key=lambda item: ({"high": 0, "medium": 1, "low": 2}.get(item.severity, 3), item.id),
    )
    return ranked[0] if ranked else None


def root_causes(swarm: list[SwarmHypothesis]) -> list[SwarmHypothesis]:
    """Подтверждённые версии корневого среза; диагностический узел, а не фон."""
    return sorted(
        (
            h
            for h in swarm
            if h.slice == ROOT_SLICE and h.status in ("confirmed", "winner")
        ),
        key=lambda h: h.weight,
        reverse=True,
    )


def reframing_required(swarm: list[SwarmHypothesis], context: FinalContextPayload | None = None) -> bool:
    """Нужно ли переворачивать постановку вопроса в вердикте."""
    if root_causes(swarm):
        return True
    if slice_peak(swarm, ROOT_SLICE) >= SLICE_SIGNAL_THRESHOLD:
        return True
    return root_anomaly(context) is not None


def feasibility_blocker(context: FinalContextPayload | None) -> dict[str, str] | None:
    """Физический блокер: нулевой доход/нет запаса при жилье и иждивенцах.

    Это не психология и не «катастрофизация»: пока базовый ресурс пробит, основной шаг
    физически неисполним, и никакой расчёт дефицита не создаёт денег.
    """
    if context is None:
        return None
    texts = [
        " ".join(entry.answers)
        for entry in (context.verified_constraints or context.confirmed_constraints)
        if entry.answers
    ]
    facts = " ".join(texts)
    raw = context.situation_framing or ""

    income_zero = bool(INCOME_ZERO_RE.search(facts)) or any(
        item.id == "income_zero_with_obligations" for item in context.structural_anomalies
    )
    obligations = bool(OBLIGATIONS_RE.search(facts)) or any(
        item.id == "income_zero_with_obligations" for item in context.structural_anomalies
    )
    runway_low = bool(RUNWAY_LOW_RE.search(facts))

    if not ((income_zero and obligations) or runway_low or (income_zero and OBLIGATIONS_RE.search(raw))):
        return None
    anomaly = root_anomaly(context)
    evidence = next(
        (entry for entry in context.verified_constraints if INCOME_ZERO_RE.search(" ".join(entry.answers))),
        None,
    )
    blocker = (
        anomaly.anomaly
        if anomaly is not None and anomaly.id == "income_zero_with_obligations"
        else (evidence.answers[0] if evidence is not None else "Доход заявлен нулевым при жилье и иждивенцах")
    )
    return {
        "blocker": barrier_short(blocker),
        "weeks": str(BLOCKER_WEEKS),
        "return_threshold": BLOCKER_RETURN_THRESHOLD,
    }


def barrier_short(text: str, limit: int = 180) -> str:
    clean = re.sub(r"\s+", " ", text).strip()
    return clean[:limit].rstrip(" ,;:—.")

TECHNICAL_REF_RE = re.compile(
    r"^(калибровка|профиль|гипотеза|зонд|отсечено|диагностика|swarm|context|profile)\.",
    re.IGNORECASE,
)
LATIN_KEY_RE = re.compile(r"[a-z_]{2,}\.[a-z_]{2,}", re.IGNORECASE)
HYPOTHESIS_ID_RE = re.compile(r"^H\d{2}$")
PROFILE_REF_RE = re.compile(r"^(?:профиль\.)?(life_nuances|contradictions_and_defenses|blind_spots)\.([A-Za-z0-9_]+)$")
PROBE_REF_RE = re.compile(r"^(?:зонд|probe)\.?(\d+)$", re.IGNORECASE)


def slice_peak(swarm: list[SwarmHypothesis], slice_name: str) -> float:
    """Максимальная уверенность живых гипотез среза (снятые не считаются сигналом)."""
    return max(
        (h.weight for h in swarm if h.slice == slice_name and h.status != "eliminated"),
        default=0.0,
    )


def has_action_goal_contradiction(profile: UserProfile | None) -> bool:
    """Доказанное противоречие «действия против цели», а не «чипс против текста»."""
    if profile is None:
        return False
    return any(
        item.status == "active" and item.evidence_count >= 2
        for item in profile.contradictions_and_defenses
    )


def confirmed_factors(swarm: list[SwarmHypothesis]) -> list[SwarmHypothesis]:
    """Иерархия правды: confirmed, иначе верх живых с уверенностью >= 0.55."""
    explicit = [h for h in swarm if h.status in ("confirmed", "winner")]
    if explicit:
        return sorted(explicit, key=lambda h: h.weight, reverse=True)
    return sorted(
        (h for h in swarm if h.status != "eliminated" and h.weight >= FALLBACK_FACT_CONFIDENCE),
        key=lambda h: h.weight,
        reverse=True,
    )


def confirmed_slice_factor(swarm: list[SwarmHypothesis], slice_name: str, threshold: float) -> bool:
    """Есть ли в срезе именно подтверждённая версия, а не просто живая с высоким весом."""
    return any(
        h.slice == slice_name and h.status in ("confirmed", "winner") and h.weight >= threshold
        for h in swarm
    )


def block_plan(
    swarm: list[SwarmHypothesis],
    profile: UserProfile | None = None,
    context: FinalContextPayload | None = None,
    strategy_space: StrategySpace | None = None,
) -> list[DossierBlockId]:
    """Какие блоки досье нужны именно этой сессии и в каком порядке.

    ``root_reframing`` больше не отдельный блок: он дублировал ``verdict`` и провоцировал
    два конкурирующих объяснения. Четвёртый блок — только подтверждённый скрытый перенос
    (``confidence >= 0.65``), иначе прикладные риски срыва.

    На этапе 05 психологический блок включается только при подтверждённом искажении:
    живой срез атрибуции сам по себе не доказательство, а рациональная защита от
    асимметричного ущерба не становится «самообманом».
    """
    plan: list[DossierBlockId] = ["verdict", "reality_vs_strategy"]
    risk_markers = risk_boundary.asymmetric_risk_markers(context, profile, strategy_space)
    if strategy_space is not None and strategy_space.selected_route_id:
        distortion_confirmed = confirmed_slice_factor(
            swarm, "cognitive_trap", SLICE_SIGNAL_THRESHOLD
        ) or has_action_goal_contradiction(profile)
        if distortion_confirmed and not risk_markers:
            plan.append("self_deception")
    elif slice_peak(swarm, "cognitive_trap") >= SLICE_SIGNAL_THRESHOLD or has_action_goal_contradiction(profile):
        plan.append("self_deception")
    if confirmed_slice_factor(swarm, "hidden_payoff", 0.65):
        plan.append("hidden_context")
    else:
        # вместо пустого «скрытого переноса нет» — прикладные риски срыва рычага
        plan.append("failure_modes")
    plan.append("leverage_action")
    return plan


def _short(text: str, limit: int = 64) -> str:
    clean = re.sub(r"\s+", " ", str(text).strip()).strip(" .,;:—-")
    if len(clean) <= limit:
        return clean
    return clean[:limit].rsplit(" ", 1)[0].rstrip(" ,;:—-") + "…"


def _hypothesis_label(hypothesis: SwarmHypothesis) -> str:
    prefix = "Фактор" if hypothesis.status in ("confirmed", "winner") else "Версия"
    return f"{prefix}: {_short(hypothesis.title)}"


def humanize_evidence_refs(
    raw: list[str],
    context: FinalContextPayload,
    profile: UserProfile | None,
    swarm: list[SwarmHypothesis],
    history: list[ProbeStep] | None = None,
    limit: int = 6,
) -> list[str]:
    """Переводит ссылки в человеческие ярлыки и выкидывает технический мусор.

    Уже человеческие ярлыки сохраняются как есть; нераспознанные ключи с латиницей
    (``калибровка.demand_signal``) отбрасываются, чтобы UI не светил внутренние id.
    """
    by_hypothesis = {h.id.upper(): h for h in swarm}
    constraints = {c.parameter_id: c for c in context.confirmed_constraints}
    nuances = {item.id: item for item in (profile.life_nuances if profile else [])}
    contradictions = {item.id: item for item in (profile.contradictions_and_defenses if profile else [])}
    blind_spots = {item.id: item for item in (profile.blind_spots if profile else [])}
    steps = {step.step: step for step in (history or [])}

    labels: list[str] = []
    for entry in raw:
        ref = re.sub(r"\s+", " ", str(entry).strip()).strip("`.,;")
        if not ref:
            continue
        label: str | None = None
        lowered = ref.lower()

        if lowered.startswith("калибровка."):
            key = ref.split(".", 1)[1]
            constraint = constraints.get(key)
            if constraint is not None and constraint.answers:
                label = f"{constraint.parameter}: {_short('; '.join(constraint.answers), 48)}"
            elif constraint is not None:
                label = f"Неизвестно: {_short(constraint.parameter, 48)}"
        else:
            profile_match = PROFILE_REF_RE.match(ref)
            if profile_match:
                layer, item_id = profile_match.group(1), profile_match.group(2).upper()
                if layer == "life_nuances" and item_id in nuances:
                    label = f"Обстоятельство: {_short(nuances[item_id].fact, 52)}"
                elif layer == "contradictions_and_defenses" and item_id in contradictions:
                    label = f"Противоречие: {_short(contradictions[item_id].declared, 52)}"
                elif layer == "blind_spots" and item_id in blind_spots:
                    label = f"Слепая зона: {_short(blind_spots[item_id].hypothesis, 52)}"
            elif lowered.startswith("гипотеза."):
                hypothesis = by_hypothesis.get(ref.split(".", 1)[1].strip().upper())
                if hypothesis is not None:
                    label = _hypothesis_label(hypothesis)
            elif HYPOTHESIS_ID_RE.match(ref.strip()):
                hypothesis = by_hypothesis.get(ref.strip().upper())
                if hypothesis is not None:
                    label = _hypothesis_label(hypothesis)
            else:
                probe_match = PROBE_REF_RE.match(ref)
                if probe_match:
                    step = steps.get(int(probe_match.group(1)))
                    if step is not None:
                        detail = step.answer.free_text or (
                            ", ".join(o.label for o in step.probe.options if o.id in step.answer.option_ids)
                        )
                        label = f"Зонд {step.step}: {_short(detail or step.read, 56)}"
                elif lowered in {"диагностика", "итог радара", "radar"}:
                    label = "Итог радара"

        if label is None:
            # «Фактор: …», «Зонд 2: …» и прочие человеческие ярлыки остаются как есть
            if TECHNICAL_REF_RE.match(ref) or LATIN_KEY_RE.search(ref) or HYPOTHESIS_ID_RE.match(ref):
                continue
            if len(ref) > 90 or len(ref) < 3:
                continue
            label = ref

        if label.lower() not in {item.lower() for item in labels}:
            labels.append(label)
        if len(labels) >= limit:
            break
    return labels


def fallback_evidence_refs(swarm: list[SwarmHypothesis], history: list[ProbeStep] | None = None) -> list[str]:
    """Проверяемая замена пустых ссылок: подтверждённый фактор, затем последний зонд."""
    facts = confirmed_factors(swarm)
    if facts:
        return [_hypothesis_label(facts[0])]
    if history:
        last = history[-1]
        return [f"Зонд {last.step}: {_short(last.read, 56)}"]
    return ["Итог радара: подтверждённых факторов нет"]
