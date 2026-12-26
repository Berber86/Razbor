"""Граница между рациональной защитой и когнитивным искажением.

Модуль не решает за модель, а даёт детерминированный предохранитель: если выбранный
маршрут несёт асимметричный невосполнимый риск, осторожность человека нельзя записывать
в патологию («паранойя», «требует нулевого риска») или продавать как самообман.
"""

from __future__ import annotations

import re

from ..schemas import FinalContextPayload, StrategyRoute, StrategySpace, UserProfile

# Только невосполнимые или базовые угрозы: здоровье, безопасность, жильё, ребёнок,
# правовой статус, жизнь без дохода. Обычная «неуверенность в рынке» сюда не входит.
IRREVERSIBLE_RISK_RE = re.compile(
    r"насили|угроз|шантаж|преслед|сталк|безопасн|"
    r"суд(?:еб|ом|а)?\b|уголов|адвокат|правоохран|депорт|виз[аы]|гражданств|опек[ау]|"
    r"ребен|ребён|дочь|сын|иждивен|уход\s+за|присмотр|"
    r"инвалид|болезн|госпитал|здоров|"
    r"жиль|аренд|ипотек|кредит|долг|"
    r"безработ|доход\w*\s*(?:=|—|-|:)?\s*(?:нулев|ноль|нет)|нет\s+дохода|"
    r"потер\w*\s+(?:жиль|работ|доход|ребен|ребён|здоров)|необратим",
    re.IGNORECASE,
)
RISK_VERDICTS = {"requires_blocker_zero", "high_tail_risk"}
PATHOLOGY_RE = re.compile(
    r"нулев\w*\s+риск|парано\w*|требует\s+(?:полн\w+\s+)?гарант|требовани\w*\s+гарант|"
    r"катастрофиз|перестрахов\w*|не\s+переносит\s+неопределен|избега\w*\s+неопределен|"
    r"гаранти\w*\s+комфорт|патологическ\w*\s+осторож|обобща\w*\s+(?:два|все|всех)",
    re.IGNORECASE,
)


def selected_route(strategy_space: StrategySpace | None) -> StrategyRoute | None:
    if strategy_space is None or not strategy_space.selected_route_id:
        return None
    return strategy_space.route(strategy_space.selected_route_id)


def _route_is_risky(route: StrategyRoute) -> bool:
    text = " ".join(
        [route.title, route.core_mechanism, route.what_it_buys, route.honest_cost_and_risks, route.first_condition]
    )
    return route.feasibility_verdict in RISK_VERDICTS or bool(IRREVERSIBLE_RISK_RE.search(text))


def is_pathologizing(text: str) -> bool:
    """Формулировка превращает защиту от реального ущерба в дефект личности.

    Отрицание («это защита, а не требование нулевого риска») — не патологизация,
    поэтому проверяем ближайший контекст перед совпадением.
    """
    value = str(text or "")
    for match in PATHOLOGY_RE.finditer(value):
        prefix = value[max(0, match.start() - 40) : match.start()].lower()
        if re.search(r"(?:а\s+не|не\s+является|вовсе\s+не|это\s+не)\b[^.!?]{0,48}$", prefix):
            continue
        return True
    return False


def _sources(
    context: FinalContextPayload | None,
    profile: UserProfile | None,
    strategy_space: StrategySpace | None,
) -> list[str]:
    lines: list[str] = []
    if strategy_space is not None:
        lines.extend(str(line) for line in strategy_space.hard_constraints_summary)
    if context is not None:
        for entry in [*context.verified_constraints, *context.confirmed_constraints]:
            if entry.answers:
                lines.append(f"{entry.parameter}: {', '.join(entry.answers)}")
        for anomaly in context.structural_anomalies:
            lines.append(anomaly.anomaly)
        if context.situation_framing:
            lines.append(context.situation_framing)
    if profile is not None:
        lines.extend(nuance.fact for nuance in profile.life_nuances)
    return lines


def asymmetric_risk_markers(
    context: FinalContextPayload | None,
    profile: UserProfile | None = None,
    strategy_space: StrategySpace | None = None,
) -> list[str]:
    """Почему выбранный маршрут требует защиты, а не «нулевого риска».

    Пустой список — нет выбранного маршрута, нет ни одного рискованного маршрута
    в пространстве или нет подтверждённых маркеров невосполнимого ущерба. Это не оценка
    личности, а границы применимости правила.
    """
    route = selected_route(strategy_space)
    if route is None:
        return []
    # Осторожность рациональна не только тогда, когда выбран сам рискованный маршрут:
    # человек мог сознательно выбрать обратимый локальный шаг, отказавшись от
    # высокорискового варианта из того же пространства решений.
    if not any(_route_is_risky(item) for item in strategy_space.routes):
        return []
    markers: list[str] = []
    seen: set[str] = set()
    for line in _sources(context, profile, strategy_space):
        cleaned = re.sub(r"\s+", " ", str(line or "")).strip()
        if not cleaned or not IRREVERSIBLE_RISK_RE.search(cleaned):
            continue
        key = cleaned.lower()[:120]
        if key in seen:
            continue
        seen.add(key)
        markers.append(cleaned[:240])
    return markers[:8]
