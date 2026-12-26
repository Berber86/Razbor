"""Детерминированный пре-процессор: структурные аномалии и уже названное вслух.

Агент 1 обязан возвращать `structural_anomalies` и `self_reported_admissions`, но живая
модель любит пропускать самое неудобное — «зачем копать, человек же спросил про своё».
Поэтому те же два блока собираются ещё и правилами, без LLM:

* ``detect_anomalies`` — ищет нестыковки в фактах (нулевой доход при жилье и иждивенцах,
  абстрактный план без механизма, заявленная проблема при обрушенном фундаменте);
* ``detect_admissions`` — вытаскивает фразы, где человек уже сам признал механику;
* ``merge_*`` — склеивает выход модели с найденным, чтобы не терять ни то, ни другое.

Модуль не вызывает LLM и не зависит от профиля: только текст и уже собранные факты.
"""

from __future__ import annotations

import re

from ..schemas import SelfReportedAdmission, StructuralAnomaly

INCOME_ZERO_RE = re.compile(
    r"доход\w*\s*(?:=|—|-|:)?\s*(?:ноль|нулев|нул\b|0\b)"
    r"|без\s+дохода|нет\s+дохода|дохода\s+нет|не\s+зарабатыва|ничего\s+не\s+зарабатыва"
    r"|остал\w*\s+без\s+(?:работы|дохода)|не\s+работаю",
    re.IGNORECASE,
)
OBLIGATIONS_RE = re.compile(
    r"аренд|ипотек|кредит|платеж|платёж|жиль|коммуналк|иждивен|на\s+мне\s+(?:семья|дети|жена|муж)"
    r"|жена|жену|жены|муж|дети|ребен|ребён|семья|семью|семьи",
    re.IGNORECASE,
)
ABSTRACT_PLAN_RE = re.compile(
    r"рывок|прорыв|потом\b|позже|со\s+временем|когда-нибудь|как-нибудь|в\s+будущем|когда\s+будет\s+готово"
    r"|начну\s+свой|свой\s+проект|своё\s+дело|свое\s+дело",
    re.IGNORECASE,
)
MECHANISM_RE = re.compile(
    r"клиент|заказчик|оффер|договор|запуск|прототип|метрик|выручк|оборот|найм|подряд|продаж"
    r"|шаг[а-я]*\s+(?:до|к|с)|план[а-я]*\s+(?:на|с)|бюджет|цифр|сумм|тыс|млн|₽|\$",
    re.IGNORECASE,
)
FOUNDATION_STRESS_RE = re.compile(
    r"выгор|истощ|депресс|здоров|болезн|не\s+сплю|сплю\s+по|энерги\w*\s+нет|сил\s+нет|апати",
    re.IGNORECASE,
)
FACADE_TOPIC_RE = re.compile(
    r"развод|разводит|разъехаться|уйти\s+из\s+найма|уволиться|сменить\s+ниш|смена\s+ниш|переезд|переехать"
    r"|уйти\s+в\s+свой|свой\s+продукт|своё\s+дело",
    re.IGNORECASE,
)

DEADLINE_RE = re.compile(
    r"к\s+(?:март|апрел|ма[юй]|июн|июл|август|сентябр|октябр|ноябр|декабр|январ|феврал)\w*"
    r"|до\s+конца\s+(?:год|месяц|квартал)\w*|дедлайн|срок\s+(?:до|—|-)|до\s+\d{1,2}\s+[а-яё]+",
    re.IGNORECASE,
)

# Параметр рамки для факта, сказанного прямо в запросе: человеческое имя, а не тег.
QUERY_FACT_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("Доход", INCOME_ZERO_RE),
    ("Жильё и платежи", OBLIGATIONS_RE),
    ("Срок", DEADLINE_RE),
)

ADMISSION_RE = re.compile(
    r"(?:я\s+)?(?:сам[аи]?\s+)?(?:уже\s+)?(?:призна|понима|знаю|вижу|осозна|догадываю|допускаю)"
    r"[а-яё]*\s*,?\s*что",
    re.IGNORECASE,
)
SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+|\n+")


def _stems(text: str) -> set[str]:
    return {word[:5] for word in re.findall(r"[а-яёa-z0-9]+", text.lower()) if len(word) > 2}


def _overlaps(left: str, right: str, threshold: int = 3) -> bool:
    return len(_stems(left) & _stems(right)) >= threshold


def _sentence_with(text: str, pattern: re.Pattern[str]) -> str:
    for sentence in SENTENCE_SPLIT_RE.split(text):
        if sentence and pattern.search(sentence):
            return sentence.strip()[:300]
    return ""


def detect_anomalies(
    query: str,
    extra_text: str = "",
    domain: str = "",
    stuck_note: str = "",
) -> list[StructuralAnomaly]:
    """Правила по тексту запроса, калибровке и профилю. Хотя бы одна аномалия всегда есть."""
    text = " ".join(part for part in (query, extra_text, domain, stuck_note) if part)
    if not text.strip():
        text = ""
    found: list[StructuralAnomaly] = []

    income_zero = bool(INCOME_ZERO_RE.search(text))
    obligations = bool(OBLIGATIONS_RE.search(text))
    if income_zero and obligations:
        quote = _sentence_with(text, INCOME_ZERO_RE) or _sentence_with(text, OBLIGATIONS_RE)
        found.append(
            StructuralAnomaly(
                id="income_zero_with_obligations",
                anomaly=(
                    "Доход заявлен нулевым при жилье, платежах и иждивенцах: непонятно, за чей счёт "
                    "семья живёт прямо сейчас и почему доход именно ноль."
                ),
                why_it_matters=(
                    "Это фундамент: пока неизвестен источник выживания, любой план про «уйти из найма» "
                    "или «сменить нишу» строится на предположении о ресурсе, которого может не быть."
                ),
                severity="high",
                kind="unexplained_survival",
            )
        )
        _ = quote

    if ABSTRACT_PLAN_RE.search(text) and not MECHANISM_RE.search(text):
        found.append(
            StructuralAnomaly(
                id="abstract_plan_without_mechanism",
                anomaly=(
                    "Упомянут абстрактный план или «рывок» без единого механизма: нет ни клиента, ни "
                    "продукта, ни суммы, ни срока — только обещание будущего действия."
                ),
                why_it_matters=(
                    "Если механизм не назван, вера в «рывок» может быть способом не начинать: "
                    "проверять надо не мотивацию, а отсутствие конструкции."
                ),
                severity="medium",
                kind="abstract_plan",
            )
        )

    if FACADE_TOPIC_RE.search(text) and FOUNDATION_STRESS_RE.search(text):
        found.append(
            StructuralAnomaly(
                id="declared_problem_over_broken_foundation",
                anomaly=(
                    "Заявлена тема решения (уход, переезд, развод, смена ниши), но рядом обрушен "
                    "фундамент: истощение, здоровье или ресурс. Симптом выбран вместо причины."
                ),
                why_it_matters=(
                    "Любой план по фасаду выполнит истощённый человек: сначала проверяется "
                    "работоспособность фундамента, иначе решение провалится по ресурсу."
                ),
                severity="high",
                kind="broken_foundation",
            )
        )

    if not found:
        found.append(
            StructuralAnomaly(
                id="unverified_request_frame",
                anomaly=(
                    "Рамка запроса не проверена: человек называет следствие («не могу начать», "
                    "«не получается»), но корень в тексте отсутствует."
                ),
                why_it_matters=(
                    "Если принять формулировку пользователя за задачу, разбор будет крутиться внутри "
                    "его же версии и не проверит более базовую поломку."
                ),
                severity="medium",
                kind="missing_root",
            )
        )
    return found


def detect_query_facts(query: str, limit: int = 4) -> list[tuple[str, str]]:
    """Факты, сказанные прямо в запросе: (параметр рамки, дословная фраза)."""
    result: list[tuple[str, str]] = []
    for sentence in SENTENCE_SPLIT_RE.split(query):
        clean = sentence.strip().rstrip(".")
        if len(clean) < 8:
            continue
        for parameter, pattern in QUERY_FACT_RULES:
            if not pattern.search(clean):
                continue
            if any(_overlaps(clean, fact) for _, fact in result):
                break
            result.append((parameter, clean[:300]))
            break
        if len(result) >= limit:
            break
    return result


def detect_admissions(query: str, extra_text: str = "", source: str = "query") -> list[SelfReportedAdmission]:
    """Фразы, где человек уже сам признал механику: их нельзя продавать обратно как открытие."""
    result: list[SelfReportedAdmission] = []
    for block, block_source in ((query, source), (extra_text, "calibration")):
        if not block:
            continue
        for sentence in SENTENCE_SPLIT_RE.split(block):
            clean = sentence.strip().rstrip(".")
            if len(clean) < 12 or not ADMISSION_RE.search(clean):
                continue
            thesis = clean[:300]
            if any(_overlaps(thesis, item.thesis) for item in result):
                continue
            result.append(
                SelfReportedAdmission(
                    thesis=thesis,
                    evidence=clean[:400],
                    source="query" if block_source == "query" else "calibration",
                )
            )
            if len(result) >= 4:
                return result
    return result


def merge_anomalies(
    from_model: list[StructuralAnomaly] | None,
    detected: list[StructuralAnomaly],
    limit: int = 5,
) -> list[StructuralAnomaly]:
    """Склейка выхода модели с правилами: приоритет у модели, дубли по смыслу убираются."""
    merged: list[StructuralAnomaly] = []
    for item in [*(from_model or []), *detected]:
        if any(_overlaps(item.anomaly, existing.anomaly) for existing in merged):
            continue
        merged.append(item)
        if len(merged) >= limit:
            break
    return merged


def merge_admissions(
    from_model: list[SelfReportedAdmission] | None,
    detected: list[SelfReportedAdmission],
    limit: int = 5,
) -> list[SelfReportedAdmission]:
    merged: list[SelfReportedAdmission] = []
    for item in [*(from_model or []), *detected]:
        if not item.thesis.strip():
            continue
        if any(_overlaps(item.thesis, existing.thesis) for existing in merged):
            continue
        merged.append(item)
        if len(merged) >= limit:
            break
    return merged
