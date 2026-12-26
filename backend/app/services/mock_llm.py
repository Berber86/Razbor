"""Детерминированный «мок-мозг» Агента 1.

Работает без сети и без ключей, но не является заглушкой-константой: он читает
запрос и профиль из prompt-а, классифицирует домен/тип тупика/срочность, ищет
лингвистические маркеры, сверяет профиль и собирает пакет калибровки по тем
параметрам реальности, которых действительно не хватает.

Нужен, чтобы весь интерфейс и формат файла сессии проверялись end-to-end
до подключения реальной LLM.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from . import risk_boundary, structural_detector

TOKEN_RE = re.compile(r"[а-яёa-z0-9]+", re.IGNORECASE)
QUERY_RE = re.compile(r'##\s*ЗАПРОС ПОЛЬЗОВАТЕЛЯ\s*\n"""\s*\n?(.*?)\n?"""', re.DOTALL)
# Профиль в промптах Агентов 1–5 идёт компактным JSON и не содержит переводов строк внутри,
# поэтому нежадный захват до следующего заголовка безопасен и не съедает соседние секции.
PROFILE_RE = re.compile(r"##\s*ПРОФИЛЬ ПОЛЬЗОВАТЕЛЯ \(JSON\)\s*\n(\{.*?\})\s*\n\s*\n##", re.DOTALL)
MISS_RECOVERY_MODE_RE = re.compile(r"##\s*РЕЖИМ\s*\n\s*miss_recovery", re.IGNORECASE)
MISS_TEXT_RE = re.compile(
    r"##\s*ПОЯСНЕНИЕ ПОЛЬЗОВАТЕЛЯ[^\n]*\n(.*?)\n\s*\n##", re.DOTALL
)


# ────────────────────────────── модель домена ────────────────────────────────


@dataclass(frozen=True)
class DomainSpec:
    key: str
    label: str
    tags: tuple[str, ...]
    keywords: tuple[str, ...]


@dataclass(frozen=True)
class GapSpec:
    id: str
    parameter: str
    category: str | None
    impact: str
    why: str
    gap_text: str
    detect: tuple[str, ...]
    mode: str
    options: tuple[tuple[str, str], ...]


DOMAINS: tuple[DomainSpec, ...] = (
    DomainSpec(
        key="career",
        label="работа и карьера",
        tags=("найм", "карьера", "ставки"),
        keywords=("работ", "увол", "оффер", "начальник", "руково", "карьер", "должност",
                  "собесед", "коллег", "компан", "найм", "повышен", "штат", "сокращ"),
    ),
    DomainSpec(
        key="business",
        label="свой продукт и бизнес",
        tags=("продукт", "рынок", "бизнес"),
        keywords=("бизнес", "продукт", "клиент", "стартап", "партнёр", "партнер", "заказчик",
                  "продаж", "франшиз", "мвп", "mvp", "рынок", "ниш", "услуг", "инвестор", "прибыл",
                  "проект", "команд", "кафе", "магазин", "общепит", "подрядчик"),
    ),
    DomainSpec(
        key="money",
        label="деньги и обязательства",
        tags=("деньги", "обязательства", "риск"),
        keywords=("деньг", "долг", "кредит", "ипотек", "доход", "зарплат", "бюджет",
                  "накоплен", "финанс", "платеж", "инвест", "заработ", "влож", "сбережен"),
    ),
    DomainSpec(
        key="family",
        label="семья и отношения",
        tags=("семья", "отношения", "обязательства"),
        keywords=("семь", "мать", "отец", "мама", "папа", "жен", "муж", "девушк", "парн",
                  "ребён", "ребен", "дет", "развод", "отношени", "родител", "брат", "сестр", "разъех"),
    ),
    DomainSpec(
        key="health",
        label="здоровье и ресурс",
        tags=("ресурс", "здоровье", "энергия"),
        keywords=("здоров", "сон", "выгор", "энерг", "устал", "врач", "диагноз", "спорт",
                  "тело", "вес", "трениров", "сплю", "болит", "силы"),
    ),
    DomainSpec(
        key="education",
        label="обучение и смена профессии",
        tags=("обучение", "карьера", "переход"),
        keywords=("учит", "учёб", "учеб", "курс", "диплом", "универ", "экзамен", "скилл",
                  "обучени", "переквалифик", "школ"),
    ),
    DomainSpec(
        key="relocation",
        label="переезд и место жизни",
        tags=("переезд", "релокация", "семья"),
        keywords=("переезд", "виза", "страна", "город", "квартир", "аренд", "жиль", "релокац",
                  "иммиграц", "перебраться"),
    ),
)

GENERAL_DOMAIN = DomainSpec(
    key="general",
    label="жизненное решение",
    tags=("решение", "тупик", "ставки"),
    keywords=(),
)


GAPS: tuple[GapSpec, ...] = (
    GapSpec(
        id="money_runway",
        parameter="Финансовая подушка",
        category="finance",
        impact="critical",
        why="Без горизонта денег любой выбор — фантазия: срок жизни решения определяется не мотивацией, а резервом.",
        gap_text="Сколько месяцев расходов выдержит бюджет, если доход остановится",
        detect=("деньг", "накоплен", "подушк", "резерв", "кредит", "ипотек", "доход", "зарплат", "финанс"),
        mode="single",
        options=(("less_month", "меньше месяца"), ("2_6_months", "2–6 месяцев"),
                 ("half_year_plus", "больше полугода"), ("no_cushion", "подушки нет")),
    ),
    GapSpec(
        id="income",
        parameter="Доход сейчас",
        category="employment",
        impact="critical",
        why="Источник и размер дохода определяют, сколько месяцев решение вообще может существовать.",
        gap_text="Откуда и в каком размере приходит доход прямо сейчас",
        detect=("доход", "зарплат", "зарабат", "получа", "подработ", "фрилан", "не работаю"),
        mode="single",
        options=(
            ("stable", "стабильный доход"),
            ("partial", "частичный / нерегулярный"),
            ("zero", "дохода нет"),
            ("no_official", "без официального дохода"),
        ),
    ),
    GapSpec(
        id="employment",
        parameter="Текущая занятость",
        category="employment",
        impact="important",
        why="Статус занятости определяет, чем ты платишь за решение: временем, доходом или свободой манёвра.",
        gap_text="В каком режиме ты работаешь сейчас",
        detect=("найм", "работаю", "официально", "самозанят", "ип", "проект", "без работы"),
        mode="single",
        options=(
            ("full_time", "наём полный день"),
            ("part_time", "частичная занятость"),
            ("self_employed", "своё дело / самозанятость"),
            ("not_working", "не работаю"),
        ),
    ),
    GapSpec(
        id="housing",
        parameter="Жильё и платежи",
        category="housing",
        impact="critical",
        why="Аренда и ипотека — жёсткий ежемесячный платёж: он не ждёт, пока решение созреет.",
        gap_text="Сколько стоит жильё и на ком оно держится",
        detect=("аренд", "ипотек", "квартир", "жиль", "платеж", "платёж"),
        mode="single",
        options=(
            ("rent", "аренда"),
            ("mortgage", "ипотека"),
            ("owned", "своё жильё без платежа"),
            ("with_family", "живу у родных"),
        ),
    ),
    GapSpec(
        id="decision_owner",
        parameter="Кто решает",
        category=None,
        impact="critical",
        why="Пока круг решающих не назван, ты можешь оптимизировать решение, которое подпишет кто-то другой.",
        gap_text="Кто физически принимает финальное решение",
        detect=("решаю", "решить сам", "решает", "согласу", "подписыва", "мнение"),
        mode="single",
        options=(("me_alone", "только я"), ("with_partner", "вместе с партнёром"),
                 ("boss_or_board", "руководство / совет"), ("external_party", "внешняя сторона")),
    ),
    GapSpec(
        id="deadline",
        parameter="Срок решения",
        category=None,
        impact="critical",
        why="Без дедлайна решение не принимается — оно просто переезжает в следующий месяц. Год за годом.",
        gap_text="Когда решение должно быть принято",
        detect=("дедлайн", "срок", "к концу", "до пятниц", "до конца", "неделю", "месяц", "квартал", "к лету"),
        mode="single",
        options=(("within_week", "до недели"), ("within_month", "до месяца"),
                 ("within_quarter", "до квартала"), ("no_deadline", "срока нет")),
    ),
    GapSpec(
        id="energy",
        parameter="Реальный ресурс",
        category="energy",
        impact="important",
        why="Сценарий, на который нет физических сил, — это план, а не решение. Усталость съедает любую стратегию.",
        gap_text="Сколько физического ресурса есть на выбранный сценарий",
        detect=("силы", "сон", "выгор", "энерг", "отдых", "сплю", "устал"),
        mode="single",
        options=(("drained", "на пределе"), ("stable", "ровно"), ("reserve", "есть запас"), ("burned_out", "выгорел")),
    ),
    GapSpec(
        id="dependents",
        parameter="Кто зависит от дохода",
        category="dependents",
        impact="important",
        why="Иждивенцы превращают личный эксперимент в обязательство перед другими — и меняют допустимый риск.",
        gap_text="Кто зависит от твоего дохода и времени",
        detect=("дет", "ребён", "ребен", "мать", "мама", "родител", "жен", "муж", "семь", "иждивен"),
        mode="multi",
        options=(("kids", "дети"), ("parents", "родители"), ("partner", "партнёр без дохода"), ("nobody", "никто")),
    ),
    GapSpec(
        id="downside",
        parameter="Цена ошибки",
        category=None,
        impact="critical",
        why="Пока не назван худший исход, ты не знаешь, что именно защищаешь. Страх без адреса управляет решением.",
        gap_text="Что конкретно теряется при худшем исходе",
        detect=("потер", "риск", "цена", "потеряю", "страшно", "боюсь"),
        mode="single",
        options=(("income", "потеря дохода"), ("money", "деньги / долг"),
                 ("reputation", "репутация"), ("time_only", "только время")),
    ),
    GapSpec(
        id="plan_b",
        parameter="План Б",
        category="options",
        impact="important",
        why="Решение без плана Б держится на вере. Наличие отхода меняет не смелость, а допустимую ставку.",
        gap_text="Есть ли работающий отходной вариант",
        detect=("план б", "запасн", "отход", "оффер", "вернусь", "подстрахов"),
        mode="multi",
        options=(("offer", "есть оффер"), ("cushion", "есть накопления"),
                 ("support", "есть поддержка"), ("no_plan", "плана нет")),
    ),
    GapSpec(
        id="leverage",
        parameter="Твоя власть",
        category=None,
        impact="important",
        why="Если реальной власти нет, «решение» — это просьба. И оценивать её надо другими критериями.",
        gap_text="Сколько реального влияния у тебя в этой ситуации",
        detect=("власт", "влия", "решаю", "зависит от", "подчин"),
        mode="single",
        options=(("full", "решаю сам"), ("partial", "влияю частично"),
                 ("low", "почти нет"), ("none", "решают другие")),
    ),
    GapSpec(
        id="resistance",
        parameter="Что удерживает",
        category=None,
        impact="important",
        why="Инерция и страх потери требуют разных действий. Если их путать, можно годами «готовиться».",
        gap_text="Что именно не даёт сдвинуться с места",
        detect=("не могу", "страх", "боюсь", "инерц", "привыч", "не решаюсь"),
        mode="single",
        options=(("fear_of_loss", "страх потерять"), ("inertia", "инерция"),
                 ("no_clarity", "нет ясности"), ("outside_pressure", "давление извне")),
    ),
    GapSpec(
        id="track_record",
        parameter="Что уже пробовал",
        category=None,
        impact="nice_to_know",
        why="Прошлые попытки показывают, где именно ломается исполнение — на старте, в середине или на выходе к людям.",
        gap_text="Какие попытки уже были и чем закончились",
        detect=("пробовал", "пытал", "начал", "запускал", "скинул", "пробн"),
        mode="single",
        options=(("tried_failed", "пробовал — провал"), ("tried_partly", "пробовал частями"),
                 ("only_planned", "только планировал"), ("nothing_yet", "ничего не делал")),
    ),
)

GAPS_BY_ID = {g.id: g for g in GAPS}

# Калибровка — только твёрдые факты реальности. Абстрактные параметры решения
# (кто решает, цена ошибки, «что удерживает») ушли в воронку парадоксов.
FACT_GAP_IDS: tuple[str, ...] = (
    "income",
    "money_runway",
    "dependents",
    "housing",
    "employment",
    "deadline",
    "energy",
    "track_record",
)


@dataclass(frozen=True)
class StuckSpec:
    value: str
    patterns: tuple[str, ...]
    note: str


STUCK_TYPES: tuple[StuckSpec, ...] = (
    StuckSpec("choice_between_options", ("выбира", "выбрать", "между", "дилемм", "не могу решит", "две опции",
                                        "два вариант", "два оффер", "две возможнос", "альтернатив"),
              "Выбор между опциями, который живёт дольше, чем любая из опций. Критериев выбора нет — поэтому нет решения."),
    StuckSpec("negotiation_conflict", ("переговор", "конфликт", "претензи", "договоритьс", "ссор", "обид", "сказать ему", "сказать ей",
                                       "не могу с ней", "не могу с ним", "говорить об этом", "разговор с",
                                       "не хочет", "против", "спор с", "арбитр"),
              "Разговор, который ты не ведёшь. Тупик держится не на анализе, а на цене прямого разговора."),
    StuckSpec("resource_exhaustion", ("нет сил", "выгор", "истощ", "не справляюс", "нет времени", "устал"),
              "Истощение, а не выбор. Любое решение кажется плохим, когда ресурса нет физически."),
    StuckSpec("fear_block", ("боюс", "страшно", "тревог", "опасени", "не решаюс", "парализ"),
              "Страх потери, а не отсутствие вариантов. Варианты есть — нет разрешения заплатить цену."),
    StuckSpec("no_clarity", ("не знаю что", "не знаю, что", "не знаю как", "не понимаю", "неясн", "туман",
                             "непонятно", "не вижу"),
              "Нет ясности по цели. Пока не назван критерий «что считается успехом», любой вариант проигрывает."),
    StuckSpec("execution_stall", ("откладыва", "тяну", "не могу начат", "никак не начн", "прокрастин", "третий год", "три года", "месяцами", "застрял", "буксую", "не доходят руки", "годами"),
              "Исполнение стоит на месте: знание есть, движения нет. Это уже не про информацию."),
)

DEFAULT_STUCK = StuckSpec("avoidance", (), "Уклонение: запрос сформулирован так, что решения в нём нет.")


@dataclass(frozen=True)
class MarkerSpec:
    kind: str
    label: str
    patterns: tuple[str, ...]
    read: str
    severity: str


MARKER_SPECS: tuple[MarkerSpec, ...] = (
    MarkerSpec(
        "absolutism",
        "Тотальная формулировка",
        ("всегда", "никогда", "каждый раз", "всё время", "все время", "постоянно", "опять", "снова",
         "третий год", "годами", "уже год", "снова и снова"),
        "Слово-абсолют превращает единичный сбой в закон природы. Так снимается вопрос «где именно точка вмешательства».",
        "medium",
    ),
    MarkerSpec(
        "catastrophizing",
        "Катастрофизация",
        ("невозможно", "нереально", "без вариантов", "шансов нет", "не получится", "бесполезно"),
        "Ситуация описана как безвыходная до того, как проверены хотя бы два сценария. Это защита от действия, а не оценка.",
        "high",
    ),
    MarkerSpec(
        "passive_voice",
        "Пассивный залог",
        ("было решено", "так вышло", "получилось так", "оказалось", "мне сказали", "меня поставили", "пришлось", "приходится", "вынужден"),
        "Действие описано без автора. Автор есть — просто он выведен из кадра, чтобы не отвечать за следующий шаг.",
        "high",
    ),
    MarkerSpec(
        "responsibility_shift",
        "Перекладывание ответственности",
        ("из-за них", "из-за него", "из-за нее", "из-за неё", "мне не дают", "мешают", "не отпускают", "они не"),
        "Причина назначена снаружи. Даже если это правда, снаружи нельзя ничего изменить — значит, и решать нечего.",
        "high",
    ),
    MarkerSpec(
        "external_attribution",
        "Внешняя атрибуция",
        ("руководство", "начальник", "компания", "рынок", "обстоятельства", "система"),
        "Ситуация объясняется через внешнюю систему. Проверь, какая часть этой системы реально под твоим контролем.",
        "medium",
    ),
    MarkerSpec(
        "hedging",
        "Хеджирование",
        ("наверное", "вроде", "как бы", "может быть", "наверно", "в принципе", "по идее", "немного",
         "кажется", "как будто", "наверное бы"),
        "Формулировка с оговорками: ты не берёшь на себя утверждение. Значит, и решение брать не готов.",
        "medium",
    ),
    MarkerSpec(
        "urgency_signal",
        "Сигнал срочности",
        ("срочно", "горит", "дедлайн", "уже месяц", "уже год", "срочняк", "сегодня", "завтра"),
        "Срочность в тексте есть — но она про давление, а не про срок. Давление подталкивает решать быстро и плохо.",
        "medium",
    ),
    MarkerSpec(
        "self_deprecation",
        "Самообесценивание",
        ("я не умею", "я слаб", "я ленивый", "у меня не получится", "я не такой", "мне не хватает"),
        "Себя назначили причиной вместо разбора механики. Самооценка не является данными о ситуации.",
        "low",
    ),
)


@dataclass(frozen=True)
class QuestionSpec:
    id: str
    question: str
    probes: str
    placeholder: str
    domains: tuple[str, ...]
    stuck_types: tuple[str, ...]
    weight: float = 1.0


QUESTIONS: tuple[QuestionSpec, ...] = (
    QuestionSpec(
        "q_silent_decision",
        "Что ты уже решил, но боишься произнести вслух?",
        "Готовое решение, спрятанное за сбором данных",
        "Например: «ухожу, просто жду повода»…",
        ("career", "business", "family", "education", "general"),
        ("execution_stall", "fear_block", "avoidance", "no_clarity"),
        1.6,
    ),
    QuestionSpec(
        "q_hidden_gain",
        "Какую выгоду ты теряешь, если проблема решится завтра?",
        "Вторичная выгода текущего положения",
        "Например: легальный повод не выходить на рынок…",
        ("career", "business", "money", "health", "education", "general"),
        ("execution_stall", "avoidance", "choice_between_options"),
        1.5,
    ),
    QuestionSpec(
        "q_who_gets_hurt",
        "Кого на самом деле больше всего заденет твоё решение — и что он тебе скажет?",
        "Реальные заинтересованные лица против заявленных",
        "Например: мать скажет, что я её бросил…",
        ("family", "career", "relocation", "money", "general"),
        ("negotiation_conflict", "fear_block", "choice_between_options"),
        1.5,
    ),
    QuestionSpec(
        "q_unchecked_fact",
        "Какой факт ты сознательно не проверял, потому что боишься результата?",
        "Управляемое незнание: чего ты избегаешь узнать",
        "Например: не спрашивал руководителя о сокращении…",
        ("career", "business", "money", "family", "health", "general"),
        ("fear_block", "avoidance", "no_clarity"),
        1.4,
    ),
    QuestionSpec(
        "q_today",
        "Если бы пришлось решить сегодня и без новых данных — что бы выбрал?",
        "Реальный баланс, который прячется за «нужно больше информации»",
        "Один вариант, без «зависит от»…",
        ("career", "business", "money", "relocation", "education", "health", "general"),
        ("choice_between_options", "no_clarity", "fear_block"),
        1.2,
    ),
    QuestionSpec(
        "q_who_wins",
        "Кто выиграет, если ты продолжишь буксовать ещё год?",
        "Выгоды окружения от твоей нерешительности",
        "Например: руководитель сохраняет дешёвого сотрудника…",
        ("career", "business", "family", "money", "general"),
        ("avoidance", "execution_stall", "negotiation_conflict"),
        1.2,
    ),
    QuestionSpec(
        "q_threshold",
        "Что должно случиться, чтобы уйти стало проще, чем остаться?",
        "Порог, за которым решение примется само — и кто его двигает",
        "Конкретное событие, не настроение…",
        ("career", "business", "family", "education", "general"),
        ("choice_between_options", "avoidance", "execution_stall"),
        1.0,
    ),
)

CATEGORY_DOMAINS: dict[str, tuple[str, ...]] = {
    "finance": ("career", "business", "money", "relocation", "education"),
    "dependents": ("family", "career", "business", "money", "relocation"),
    "housing": ("money", "career", "business", "relocation"),
    "employment": ("career", "business", "money", "education"),
    "energy": ("health", "career", "business", "education"),
    "options": ("career", "business", "education", "relocation"),
}

# Канон Итерации 4 → категории, по которым мок исторически раскладывал домены/пробелы.
PROFILE_CATEGORY_ALIASES: dict[str, tuple[str, ...]] = {
    "finance": ("finance", "housing"),
    "obligations": ("dependents", "obligations"),
    "health": ("energy", "health"),
    "career": ("employment", "options", "career"),
    "relationships": ("relationships", "family"),
}


def _legacy_categories(category: object) -> tuple[str, ...]:
    key = str(category or "").strip().lower()
    return PROFILE_CATEGORY_ALIASES.get(key, (key,))


IMPACT_RANK = {"critical": 0, "important": 1, "nice_to_know": 2}


# ─────────────────────────────── утилиты ─────────────────────────────────────


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").lower()).strip()


def _tokens(text: str) -> set[str]:
    return {t for t in TOKEN_RE.findall(_norm(text)) if len(t) > 2}


def _stems(text: str) -> set[str]:
    return {t[:4] for t in _tokens(text)}


def _has(query: str, patterns: tuple[str, ...]) -> bool:
    return any(p in query for p in patterns)


def _extract_query(user_prompt: str) -> str:
    match = QUERY_RE.search(user_prompt)
    if match:
        return match.group(1).strip()
    return user_prompt.strip()[:2000]


def _extract_profile(user_prompt: str) -> dict[str, Any]:
    match = PROFILE_RE.search(user_prompt)
    if not match:
        return {}
    try:
        return json.loads(match.group(1))
    except json.JSONDecodeError:
        return {}


def _today(user_prompt: str) -> datetime:
    match = re.search(r"##\s*ДАТА\s*\n\s*(\d{4}-\d{2}-\d{2})", user_prompt)
    if match:
        return datetime.fromisoformat(match.group(1)).replace(tzinfo=timezone.utc)
    return datetime.now(timezone.utc)


def _detect_domain(query: str) -> DomainSpec:
    best, best_score = GENERAL_DOMAIN, 0
    for domain in DOMAINS:
        score = sum(1 for kw in domain.keywords if kw in query)
        if score > best_score:
            best, best_score = domain, score
    return best


def _detect_stuck(query: str) -> StuckSpec:
    for spec in STUCK_TYPES:
        if _has(query, spec.patterns):
            return spec
    return DEFAULT_STUCK


def _detect_urgency(query: str) -> tuple[str, str]:
    critical = ("сегодня", "прямо сейчас", "сейчас же", "завтра", "горит", "авария", "уже увол", "до конца дня", "через день")
    high = ("срочно", "дедлайн", "на этой неделе", "до конца недели", "через неделю", "до пятниц", "в течение недели")
    medium = ("месяц", "квартал", "к лету", "до конца года", "через полгода", "к сентябр", "две недели", "пару недель")
    if _has(query, critical):
        return "critical", "Срок измеряется днями. В таком режиме ты выбираешь не лучший вариант, а самый быстрый выход из давления."
    if _has(query, high):
        return "high", "Недельный горизонт. Это ещё позволяет один расчётный шаг, но не полноценный сбор данных."
    if _has(query, medium):
        return "medium", "Срок в запросе есть, но размытый. Такой горизонт обычно означает, что решение уже откладывалось."
    return "low", "Прямого срока нет. Отсутствие срока при такой формулировке — это и есть способ не решать: ничего не горит, значит, можно тянуть."


def _sentences(text: str) -> list[str]:
    parts = re.split(r"(?<=[.!?…])\s+|\n+", text)
    return [p.strip(" \t-—•") for p in parts if p and p.strip()]


def _explicit_facts(query: str) -> list[str]:
    facts: list[str] = []
    markers = ("есть", "работаю", "живу", "плачу", "должен", "получаю", "занимаю", "нанял",
               "нанимаю", "предложили", "сказали", "уже", "год", "месяц", "проект", "компан")
    for sentence in _sentences(query):
        if len(facts) >= 4:
            break
        if re.search(r"\d", sentence) or _has(sentence.lower(), markers):
            facts.append(sentence[:240])
    if not facts:
        facts = [query.strip()[:240]]
    return facts


def _markers(query: str) -> list[dict[str, Any]]:
    lowered = _norm(query)
    found: list[dict[str, Any]] = []
    used_kinds: set[str] = set()

    for spec in MARKER_SPECS:
        if spec.kind in used_kinds:
            continue
        for pattern in spec.patterns:
            idx = lowered.find(pattern)
            if idx == -1:
                continue
            quote = _quote_for(query, lowered, pattern)
            found.append(
                {
                    "quote": quote,
                    "kind": spec.kind,
                    "label": spec.label,
                    "read": spec.read.strip(),
                    "severity": spec.severity,
                }
            )
            used_kinds.add(spec.kind)
            break
        if len(found) >= 5:
            break

    if len(found) < 3:
        has_number = bool(re.search(r"\d", query))
        found.append(
            {
                "quote": query.strip()[:90] + ("…" if len(query.strip()) > 90 else ""),
                "kind": "omission",
                "label": "Пропуск конкретики",
                "read": (
                    "В формулировке нет ни одного числа, срока или имени, за которое можно зацепиться. "
                    "Так ситуация описывается, когда её не хотят проверять на фактах."
                    if not has_number
                    else "Числа есть, но нет ни срока, ни ответственного — то есть нет рамки, в которой решение вообще возможно."
                ),
                "severity": "high" if not has_number else "medium",
            }
        )

    order = {"critical": 0, "high": 1, "medium": 2, "low": 3}
    found.sort(key=lambda m: order.get(m["severity"], 9))
    return found[:5]


def _quote_for(original: str, lowered: str, pattern: str) -> str:
    idx = lowered.find(pattern)
    if idx == -1:
        return original.strip()[:90]
    sentence_start = max(lowered.rfind(".", 0, idx), lowered.rfind("!", 0, idx), lowered.rfind("?", 0, idx))
    sentence_start = sentence_start + 1 if sentence_start != -1 else 0
    ends = [p for p in (lowered.find(".", idx), lowered.find("!", idx), lowered.find("?", idx)) if p != -1]
    sentence_end = min(ends) if ends else len(original)
    quote = original[sentence_start : sentence_end + (1 if ends else 0)].strip()
    return quote or original.strip()[:90]


EMOTION_STEMS = {"боюсь", "боятс", "хочет", "хочу", "надо", "могу", "очень", "просто", "сейчас", "всегда"}


def _contradictions(query: str, profile: dict[str, Any]) -> list[dict[str, Any]]:
    query_stems = _stems(query) - EMOTION_STEMS
    needs_two = len(_tokens(query)) >= 6
    result: list[dict[str, Any]] = []

    for item in profile.get("contradictions_and_defenses", []) or []:
        profile_stems = (_stems(item.get("declared", "")) | _stems(item.get("observed_pattern", ""))) - EMOTION_STEMS
        overlap = query_stems & profile_stems
        threshold = 2 if needs_two else 1
        # «не боюсь потерять работу» и «боюсь потерять работу» — одно поле, поэтому пересечение по стемам достаточно
        if len(overlap) < threshold:
            continue
        result.append(
            {
                "profile_ref": f"contradictions_and_defenses.{item.get('id')}",
                "declared": item.get("declared", ""),
                "observed": item.get("observed_pattern", ""),
                "note": (
                    "В запросе снова звучит то же заявление, хотя профиль фиксирует обратное поведение: "
                    f"{item.get('observed_pattern', '')}. Механизм защиты — {item.get('defense_mechanism', '')}. "
                    "Расхождение не снято, значит, часть запроса — это его обслуживание, а не описание проблемы."
                ),
            }
        )

    return result[:2]


def _known_from_profile(
    profile: dict[str, Any], domain: DomainSpec, now: datetime
) -> list[dict[str, Any]]:
    known: list[dict[str, Any]] = []

    for nuance in profile.get("life_nuances", []) or []:
        category = nuance.get("category", "")
        domains_covered = {d for alias in _legacy_categories(category) for d in CATEGORY_DOMAINS.get(alias, ())}
        if domain.key not in domains_covered:
            continue
        expires_raw = nuance.get("expires_at")
        is_current = nuance.get("is_current")
        if is_current is None and expires_raw:
            try:
                is_current = datetime.fromisoformat(str(expires_raw).replace("Z", "+00:00")) > now
            except ValueError:
                is_current = True
        stale = not bool(is_current)
        known.append(
            {
                "source_layer": "life_nuances",
                "source_id": nuance.get("id", "?"),
                "category": category or None,
                "fact": nuance.get("fact", ""),
                "why_used": (
                    "Срок актуальности факта истёк — как данность не использовать, но обязательно перепроверить: это может менять весь расчёт."
                    if stale
                    else "Факт актуален — повторно не спрашиваем, используем как вводную."
                ),
                "stale": stale,
            }
        )

    traits = sorted(
        profile.get("traits_and_cognitive", []) or [],
        key=lambda t: float(t.get("confidence", 0)),
        reverse=True,
    )
    for trait in traits[:2]:
        known.append(
            {
                "source_layer": "traits_and_cognitive",
                "source_id": trait.get("id", "?"),
                "fact": trait.get("label", ""),
                "why_used": "Устойчивый паттерн: объясняет, почему типовой совет «просто начни» здесь не сработает.",
                "stale": False,
            }
        )

    return known[:6]


def _nuance_covers_gap(nuance: dict[str, Any], gap_category: str) -> bool:
    """Точная проверка: «карьера» в каноне не должна закрывать вопрос про план Б."""
    fact = _norm(str(nuance.get("fact") or ""))
    if gap_category == "options":
        return any(key in fact for key in ("план б", "отход", "запасн", "резервн"))
    if gap_category == "housing":
        return any(key in fact for key in ("ипотек", "аренд", "квартир", "жиль"))
    return gap_category in _legacy_categories(nuance.get("category"))


def _gap_status(
    gap: GapSpec, query: str, profile: dict[str, Any], now: datetime
) -> tuple[bool, bool, str | None]:
    """(покрыт запросом, покрыт актуальным профилем, id факта профиля)."""
    covered_by_query = _has(_norm(query), gap.detect)
    covered_by_profile = False
    profile_ref: str | None = None
    if gap.category:
        for nuance in profile.get("life_nuances", []) or []:
            if not _nuance_covers_gap(nuance, gap.category):
                continue
            is_current = nuance.get("is_current")
            if is_current is None and nuance.get("expires_at"):
                try:
                    is_current = datetime.fromisoformat(
                        str(nuance["expires_at"]).replace("Z", "+00:00")
                    ) > now
                except ValueError:
                    is_current = True
            if is_current:
                covered_by_profile = True
                profile_ref = nuance.get("id")
                break
    return covered_by_query, covered_by_profile, profile_ref


def _select_fact_gaps(query: str, profile: dict[str, Any], now: datetime) -> list[GapSpec]:
    """Только фактические параметры реальности; абстрактные вопросы ушли в парадоксы."""
    facts = [GAPS_BY_ID[gap_id] for gap_id in FACT_GAP_IDS]
    uncovered: list[GapSpec] = []
    known_in_query: list[GapSpec] = []
    known_in_profile: list[GapSpec] = []
    for gap in facts:
        in_query, in_profile, _ = _gap_status(gap, query, profile, now)
        if in_profile:
            known_in_profile.append(gap)
        elif in_query:
            known_in_query.append(gap)
        else:
            uncovered.append(gap)
    return (uncovered + known_in_query + known_in_profile)[:5]


def _stakes(domain: DomainSpec, query: str) -> str:
    if _has(_norm(query), ("деньг", "доход", "зарплат", "кредит", "ипотек", "долг")):
        return "Заявленные ставки — деньги и доход. Но в запросе не сказано, какой конкретно суммой и на каком горизонте ты рискуешь."
    if domain.key == "family":
        return "Ставка — отношения и обязательства перед близкими. Формально она не измерена: что именно ты потеряешь при худшем исходе, не названо."
    if domain.key == "health":
        return "Ставка — физический ресурс, и он уже частично потрачен. Это не тот случай, где можно «дотерпеть»."
    if domain.key == "career":
        return "Ставка — карьерный трек и месяцы, которые уходят на поддержание текущего положения. Цена бездействия не названа вовсе."
    return "Ставки в запросе не названы. Это и есть главный пробел: непонятно, что именно защищается решением."


def _situation_oneline(domain: DomainSpec, stuck: StuckSpec, urgency: str) -> str:
    urgency_text = {
        "critical": "срок — дни",
        "high": "срок — недели",
        "medium": "срок размыт, но существует",
        "low": "срока нет",
    }[urgency]
    first_clause = stuck.note.split(".")[0].strip()
    if first_clause:
        first_clause = first_clause[0].upper() + first_clause[1:]
    return f"{domain.label.capitalize()}. {first_clause}. {urgency_text.capitalize()}."


def _select_questions(
    domain: DomainSpec, stuck: StuckSpec, query: str
) -> list[QuestionSpec]:
    scored: list[tuple[float, int, QuestionSpec]] = []
    for index, question in enumerate(QUESTIONS):
        score = question.weight
        if domain.key in question.domains:
            score += 2.0
        if stuck.value in question.stuck_types:
            score += 3.0
        scored.append((score, -index, question))

    scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
    count = 1 if len(query) > 420 else 2
    return [item[2] for item in scored[:count]]


def _plural(n: int, one: str, few: str, many: str) -> str:
    if n % 10 == 1 and n % 100 != 11:
        return one
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return few
    return many


def _intro(groups: list[GapSpec]) -> str:
    names = ", ".join(g.parameter.lower() for g in groups)
    word = _plural(len(groups), "параметр", "параметра", "параметров")
    return (
        f"{len(groups)} {word}, которые меняют вес решения ({names}). "
        "Остальное — вкус. Отвечай по факту, а не по желаемому: агент считает не то, что ты хочешь сказать, а то, что есть."
    )


# ─────────────────────────── воронка парадоксов ──────────────────────────────


PARADOX_ROUND_RE = re.compile(r"##\s*НОМЕР РАУНДА:\s*([123])")
PARADOX_HISTORY_RE = re.compile(
    r"##\s*ИСТОРИЯ ПАРАДОКСОВ \(JSON\)[^\n]*\n(\[.*?\])\s*\n\s*\n##", re.DOTALL
)
PARADOX_ANOMALIES_RE = re.compile(
    r"##\s*СТРУКТУРНЫЕ АНОМАЛИИ[^\n]*\n(\[.*?\])\s*\n\s*\n##", re.DOTALL
)


def _paradox_history(user_prompt: str) -> list[dict[str, Any]]:
    match = PARADOX_HISTORY_RE.search(user_prompt)
    if not match:
        return []
    try:
        parsed = json.loads(match.group(1))
    except json.JSONDecodeError:
        return []
    return [item for item in parsed if isinstance(item, dict)] if isinstance(parsed, list) else []


def _paradox_free_texts(history: list[dict[str, Any]]) -> list[str]:
    texts: list[str] = []
    for round_item in history:
        for paradox in round_item.get("paradoxes") or []:
            if not isinstance(paradox, dict):
                continue
            text = str(paradox.get("free_text") or "").strip()
            if text:
                texts.append(text)
    return texts


def _paradox_selected(history: list[dict[str, Any]]) -> list[str]:
    selected: list[str] = []
    for round_item in history:
        for paradox in round_item.get("paradoxes") or []:
            if isinstance(paradox, dict):
                selected.extend(str(item) for item in (paradox.get("selected_options") or []))
    return selected


def _paradox_round_payload(user_prompt: str) -> dict[str, Any]:
    match = PARADOX_ROUND_RE.search(user_prompt)
    number = int(match.group(1)) if match else 1
    history = _paradox_history(user_prompt)
    query = _extract_query(user_prompt)
    domain = _detect_domain(_norm(query))
    free_texts = _paradox_free_texts(history)
    selected = _paradox_selected(history)

    def paradox(index: int, title: str, question: str, options: list[str]) -> dict[str, Any]:
        return {
            "id": f"p{number}_{index}",
            "title": title,
            "question": question,
            "options": options,
        }

    if number == 2:
        if free_texts:
            lead = free_texts[0]
            snippet = re.sub(r"\s+", " ", lead)[:80].rstrip(" ,;:—")
            paradoxes = [
                paradox(
                    1,
                    "Новый след из свободного ответа",
                    f"Ты написал: «{snippet}». Какой механизм за этим стоит?",
                    [
                        "Разовая помощь на конкретный срок",
                        "Регулярный поток от другого человека",
                        "Долг с условиями возврата",
                        "Договорённость без денег",
                    ],
                ),
                paradox(
                    2,
                    "Цена текущей конструкции",
                    "Что конкретно ты теряешь, если всё останется как есть ещё год?",
                    [
                        "Запас уходит на обязательства",
                        "Другой человек теряет терпение",
                        "Здоровье и сон садятся",
                        "Год уходит без запуска",
                    ],
                ),
            ]
        else:
            paradoxes = [
                paradox(
                    1,
                    "Что осталось необъяснённым",
                    "Какой ответ Раунда 1 был ближе всего к правде, но не назвал механизм?",
                    [
                        "Деньги приходят без названного источника",
                        "Пауза держится на чужом решении",
                        "Обязательства больше дохода",
                        "Выход упирается в страх потерять базу",
                    ],
                ),
                paradox(
                    2,
                    "Цена текущей конструкции",
                    "Что конкретно ты теряешь, если всё останется как есть ещё год?",
                    [
                        "Запас уходит на обязательства",
                        "Другой человек теряет терпение",
                        "Здоровье и сон садятся",
                        "Год уходит без запуска",
                    ],
                ),
            ]
        return {"round_number": 2, "paradoxes": paradoxes}

    if number == 3:
        root_option = selected[0][:110] if selected else "Пауза снимает тревогу"
        options = [root_option]
        for candidate in ("Чужой доход закрывает базовую жизнь", "На выход физически нет денег", "Выгода от паузы"):
            if candidate not in options and len(options) < 3:
                options.append(candidate)
        return {
            "round_number": 3,
            "paradoxes": [
                paradox(
                    1,
                    "Корневой нерв",
                    "Что удерживает систему в текущем виде, даже когда ты видишь её цену?",
                    options,
                )
            ],
        }

    label = domain.label
    paradoxes = [
        paradox(
            1,
            "Экономика выживания",
            f"За чей счёт жизнь и обязательства закрываются прямо сейчас, пока тема «{label}» не решена?",
            [
                "Доход есть, но в разговоре не назван",
                "Помогают родные или партнёр",
                "Живу на накопления и продажи",
                "Долги и кредиты закрывают разрыв",
                "Держит доход от другой деятельности",
            ],
        ),
        paradox(
            2,
            "Механика паузы вместо рывка",
            "Что конкретно должно произойти, чтобы движение началось в этом месяце?",
            [
                "Появится гарантированный доход",
                "Наступит подходящий момент",
                "Найдётся конкретный первый шаг",
                "Уйдёт страх потерять текущее",
                "Кто-то другой даст разрешение",
            ],
        ),
        paradox(
            3,
            "Роли и обязательства",
            "Кто в этой конструкции принимает решение и кто платит цену?",
            [
                "Решение за меня принимает другой",
                "Я содержу других и не могу рисковать",
                "Меня содержит другой человек",
                "Обязательства скрыты от близких",
                "Каждый в семье сам за себя",
            ],
        ),
    ]
    return {"round_number": 1, "paradoxes": paradoxes}


def _mock_truth_parameter(text: str) -> str:
    lowered = text.lower()
    if re.search(r"доход|зарплат|получа|работ|заработ", lowered):
        return "Доход"
    if re.search(r"аренд|ипотек|кредит|долг|плат|обязательств", lowered):
        return "Обязательства"
    if re.search(r"брат|сестр|родн|помога|перевод", lowered):
        return "Поддержка родных"
    if re.search(r"ребен|ребён|дет|мать|отец|жена|муж|семь|иждивен", lowered):
        return "Иждивенцы"
    return "Уточнение из парадоксов"


def _mock_resolved_anomalies(
    user_prompt: str,
    free_texts: list[str],
    selected: list[str],
) -> list[dict[str, str]]:
    """Мок-детектив закрывает только те аномалии, под которые в ответах есть фактический материал."""
    anomalies = _json_block(PARADOX_ANOMALIES_RE, user_prompt, [])
    answers = [text for text in free_texts if len(text) >= 8] + [text for text in selected if len(text) >= 8]
    if not anomalies or not answers:
        return []
    money_markers = (
        "доход",
        "зарплат",
        "заработ",
        "работ",
        "помога",
        "родн",
        "родител",
        "партн",
        "накоплен",
        "кредит",
        "долг",
        "ипотек",
        "аренд",
        "денег",
        "перевод",
        "содерж",
    )
    health_markers = ("здоров", "сон", "устал", "истощ", "выгор", "врач", "болезн")
    # «Потому/из-за» — связка, а не корень: рамку закрывает только названный механизм или цена.
    root_markers = ("держ", "выгод", "боюсь", "страх", "решен", "привыч", "семь", "мать", "отец")
    resolved: list[dict[str, str]] = []
    for item in anomalies:
        if not isinstance(item, dict) or not item.get("id"):
            continue
        text = f"{item.get('id', '')} {item.get('anomaly', '')} {item.get('kind', '')}".lower()
        match: str | None = None
        if "рамка запроса" in text:
            # Рамку закрывает только дословный ответ с причинной связкой: чекбокс — не факт.
            match = next(
                (
                    answer
                    for answer in free_texts
                    if len(answer) >= 15 and any(marker in answer.lower() for marker in root_markers)
                ),
                None,
            )
            markers = ()
        elif any(word in text for word in ("выжив", "доход", "фундамент", "ресурс", "broken_foundation")):
            markers = money_markers + health_markers
        elif any(word in text for word in ("абстракт", "рывок", "план")):
            markers = ("момент", "шаг", "разреш", "гарантир", "страх", "появ")
        elif any(word in text for word in ("роль", "отношен", "решени", "чуж")):
            markers = ("решен", "содерж", "помога", "родн", "партн", "семь", "мать", "отец", "жена", "муж")
        else:
            markers = root_markers
        if match is None and markers:
            match = next((answer for answer in answers if any(marker in answer.lower() for marker in markers)), None)
        if match is None:
            continue
        resolved.append(
            {
                "anomaly_id": str(item["id"]),
                "resolved_fact": re.sub(r"\s+", " ", match).strip()[:500],
            }
        )
    return resolved


def _paradox_synthesis_payload(user_prompt: str) -> dict[str, Any]:
    history = _paradox_history(user_prompt)
    free_texts = _paradox_free_texts(history)
    selected = _paradox_selected(history)

    truths: list[str] = []
    for text in free_texts[:2]:
        clean = re.sub(r"\s+", " ", text).strip()[:220]
        truths.append(
            f"Свободный ответ вскрыл новый факт: «{clean}» — он меняет расчёт базового ресурса, "
            "а не только формулировку запроса."
        )
    frames = (
        "«{option}» — не случайность, а способ удерживать равновесие: пока он работает, "
        "цена решения остаётся неоплаченной.",
        "Второй контур — «{option}»: он объясняет, почему сдвиг откладывается, даже когда ресурс формально есть.",
        "Корневой нерв — «{option}»: пока он приносит выгоду, любая новая формулировка не меняет цену.",
        "Цена, которую ты уже платишь, — «{option}»: она маскируется под заботу о безопасности.",
        "Опора, на которой держится равновесие, — «{option}»: убери её, и решение придётся оплатить.",
    )
    seen_options: set[str] = set()
    for option in selected:
        key = option.strip().lower()
        if not key or key in seen_options:
            continue
        seen_options.add(key)
        frame = frames[min(len(seen_options) - 1, len(frames) - 1)]
        truths.append(frame.format(option=option.strip()[:160]))
        if len(truths) >= 5:
            break
    if len(truths) < 3:
        fallback = [
            "Запрос описывает следствие, но не объясняет, за счёт чего существует базовая жизнь.",
            "Пока источник базового ресурса не назван, любой план упирается в неизвестную опору.",
            "Отказ выбирать — тоже выбор: он сохраняет текущую цену и снимает необходимость платить новую.",
        ]
        for item in fallback:
            if item not in truths:
                truths.append(item)
            if len(truths) >= 3:
                break
    deduped: list[str] = []
    for truth in truths:
        if truth not in deduped:
            deduped.append(truth)

    facts: list[dict[str, str]] = []
    seen: set[str] = set()
    for text in free_texts:
        clean = re.sub(r"\s+", " ", text).strip()
        if not clean or clean.lower() in seen:
            continue
        has_number = bool(re.search(r"\d", clean))
        has_fact_marker = bool(
            re.search(r"доход|зарплат|получа|работ|аренд|ипотек|кредит|долг|плат|ребен|ребён|дет|иждивен", clean.lower())
        )
        if not (has_number or has_fact_marker):
            continue
        seen.add(clean.lower())
        facts.append({"parameter": _mock_truth_parameter(clean), "answer": clean[:400]})
        if len(facts) >= 4:
            break

    return {
        "synthesized_truths": deduped[:8],
        "new_verified_constraints": facts,
        "resolved_anomalies": _mock_resolved_anomalies(user_prompt, free_texts, selected),
        "new_open_anomalies": [],
    }


def _miss_recovery_payload(user_prompt: str) -> dict[str, Any]:
    """Детерминированное восстановление мока: новые версии из дословного пояснения, без шаблонных карточек."""
    match = MISS_TEXT_RE.search(user_prompt)
    miss = re.sub(r"\s+", " ", (match.group(1) if match else "")).strip()
    short = (miss[:90] or "пользователь не назвал точное место обрыва").strip(" «»")
    hypotheses = [
        {
            "slice": "root_reframing",
            "title": (
                f"Обрыв в другом месте: пояснение «{short}» указывает на скрытый узел, "
                "который карточки не проверяли"
            ),
            "description": (
                "Модель проверяла не тот контур: реальный механизм удерживает ситуацию до выбора, "
                "поэтому предложенные карточки прошли мимо."
            ),
            "replaces_hypothesis_id": None,
        },
        {
            "slice": "hidden_payoff",
            "title": (
                "Цена удержания: ситуация держится на выгоде, которую нельзя назвать, "
                "пока карточки описывают не тот механизм"
            ),
            "description": (
                "Пояснение пользователя открывает вторую выгоду: сохранять текущее положение дешевле, "
                "чем платить за названный выход."
            ),
            "replaces_hypothesis_id": None,
        },
        {
            "slice": "cognitive_trap",
            "title": (
                "Ошибка выбора модели: вопрос собирает не тот контур, поэтому ответ «мимо» "
                "скрывает реальную развилку"
            ),
            "description": (
                "Отброшенные карточки были построены на ложной атрибуции; проверять нужно то, "
                "что пользователь назвал своим обрывом."
            ),
            "replaces_hypothesis_id": None,
        },
        {
            "slice": "strategy_and_mechanics",
            "title": (
                f"Системная блокировка действия: пояснение «{short}» показывает ограничение, "
                "которое сильнее мотивации"
            ),
            "description": (
                "Механизм блокирует сам шаг, а не мотивацию: пока ограничение не названо, "
                "любая тактика возвращает ситуацию в исходную точку."
            ),
            "replaces_hypothesis_id": None,
        },
    ]
    return {
        "read": f"Карточки прошли мимо: пользователь указал на «{short}».",
        "hypotheses": hypotheses,
        "next_focus": "Проверить названный обрыв как механизм, а не повторять отброшенный контур карточек.",
    }


# ─────────────────────────────── генерация ───────────────────────────────────


def generate(system_prompt: str, user_prompt: str) -> str:  # noqa: ARG001 — сигнатура как у реального клиента
    # Воронка парадоксов: раунды и финальный синтез различаются маркером «## РЕЖИМ».
    if "## РЕЖИМ: paradox_synthesis" in user_prompt:
        return json.dumps(_paradox_synthesis_payload(user_prompt), ensure_ascii=False)
    if "## РЕЖИМ: paradox_round" in user_prompt:
        return json.dumps(_paradox_round_payload(user_prompt), ensure_ascii=False)
    if MISS_RECOVERY_MODE_RE.search(user_prompt):
        return json.dumps(_miss_recovery_payload(user_prompt), ensure_ascii=False)

    # Итерация 4: Агент 5 опознаётся по тому же маркеру «## РЕЖИМ» и разбирается первым.
    if MEMORY_MODE_RE.search(user_prompt):
        return json.dumps(_memory_payload(user_prompt), ensure_ascii=False)

    # Шаг 2/3: пространство решений строится до досье.
    if STRATEGY_MODE_RE.search(user_prompt):
        return json.dumps(_strategy_payload(user_prompt), ensure_ascii=False)

    # Итерация 3: три режима Агента 4 различаются маркером «## РЕЖИМ».
    mode_match = DOSSIER_MODE_RE.search(user_prompt)
    if mode_match:
        mode = mode_match.group(1)
        if mode == "challenge":
            return json.dumps(_challenge_payload(user_prompt), ensure_ascii=False)
        if mode == "deep_dive":
            return json.dumps(_deep_dive_payload(user_prompt), ensure_ascii=False)
        return json.dumps(_dossier_payload(user_prompt), ensure_ascii=False)

    # Итерация 2: те же промпты, что уходят в реальную модель, но с детерминированным «мозгом».
    if "## ПАРАМЕТРЫ РОЯ" in user_prompt:
        return json.dumps(_swarm_payload(user_prompt), ensure_ascii=False)
    if "## ГРАНИЦЫ ЦИКЛА" in user_prompt:
        return json.dumps(_probe_payload(user_prompt), ensure_ascii=False)
    if "## ОТВЕТ ПОЛЬЗОВАТЕЛЯ (JSON)" in user_prompt:
        return json.dumps(_verdicts_payload(user_prompt), ensure_ascii=False)

    query = _extract_query(user_prompt)
    profile = _extract_profile(user_prompt)
    now = _today(user_prompt)
    lowered = _norm(query)

    domain = _detect_domain(lowered)
    stuck = _detect_stuck(lowered)
    urgency, urgency_note = _detect_urgency(lowered)
    selected_gaps = _select_fact_gaps(query, profile, now)
    # Этап 1 больше не задаёт открытые вопросы: они переехали в воронку парадоксов.
    questions: list[QuestionSpec] = []

    markers = _markers(query)
    contradictions = _contradictions(query, profile)
    known = _known_from_profile(profile, domain, now)
    stale_known = [k for k in known if k["stale"]]
    fresh_profile_refs = {k["source_id"] for k in known if not k["stale"]}

    gaps_payload = []
    for gap in selected_gaps:
        in_query, in_profile, _ = _gap_status(gap, query, profile, now)
        gaps_payload.append(
            {
                "id": gap.id,
                "gap": gap.gap_text,
                "why_it_matters": gap.why,
                "impact": gap.impact,
                "covered_by_profile": bool(in_profile),
            }
        )

    groups_payload = [
        {
            "id": gap.id,
            "parameter": gap.parameter,
            "why_it_matters": gap.why,
            "mode": gap.mode,
            "options": [{"id": oid, "label": label} for oid, label in gap.options],
        }
        for gap in selected_gaps
    ]
    # страховка контракта: 3–5 групп всегда
    used = {g["id"] for g in groups_payload}
    fallback = sorted(
        [GAPS_BY_ID[gap_id] for gap_id in FACT_GAP_IDS],
        key=lambda g: (bool(_gap_status(g, query, profile, now)[1]), IMPACT_RANK.get(g.impact, 9)),
    )
    for gap in fallback:
        if len(groups_payload) >= 3:
            break
        if gap.id in used:
            continue
        groups_payload.append(
            {
                "id": gap.id,
                "parameter": gap.parameter,
                "why_it_matters": gap.why,
                "mode": gap.mode,
                "options": [{"id": oid, "label": label} for oid, label in gap.options],
            }
        )
        used.add(gap.id)

    questions_payload = [
        {
            "id": q.id,
            "question": q.question,
            "why_this_stings": q.probes,
            "placeholder": q.placeholder,
        }
        for q in questions
    ]

    gaps_for_prompt = [GAPS_BY_ID[g["id"]] for g in groups_payload]

    seed = hashlib.sha256(query.encode("utf-8")).hexdigest()[:6]
    detected_anomalies = structural_detector.detect_anomalies(
        query,
        extra_text=" ".join(_explicit_facts(query)),
    )
    detected_admissions = structural_detector.detect_admissions(query)
    extraction = {
        "domain": domain.label,
        "domain_tags": list(domain.tags),
        "stuck_type": stuck.value,
        "stuck_type_note": stuck.note,
        "urgency": urgency,
        "urgency_note": urgency_note,
        "situation_oneline": _situation_oneline(domain, stuck, urgency),
        "explicit_facts": _explicit_facts(query),
        "stakes_guess": _stakes(domain, lowered),
        "linguistic_markers": markers,
        "contradictions": contradictions,
        "context_gaps": gaps_payload,
        "known_from_profile": known,
        # структурные аномалии и уже названное вслух: материал первого среза и анти-попугая
        "structural_anomalies": [item.model_dump(mode="json") for item in detected_anomalies],
        "self_reported_admissions": [item.model_dump(mode="json") for item in detected_admissions],
    }

    schema = {
        "intro": _intro(gaps_for_prompt),
        "chip_groups": groups_payload,
        "optional_questions": questions_payload,
    }

    # диагностический хвост помогает отлаживать мок; в контракт не уходит
    _ = (fresh_profile_refs, stale_known, seed)
    return json.dumps({"initial_extraction": extraction, "calibration_schema": schema}, ensure_ascii=False)


# ─────────────────────────────────────────────────────────────────────────────
# Итерация 2: мок-Агент 2 (рой) и мок-Агент 3 (зонды и вердикты)
# ─────────────────────────────────────────────────────────────────────────────

SWARM_SLICES: tuple[str, ...] = (
    "root_reframing",
    "economics_and_resources",
    "strategy_and_mechanics",
    "risk_and_constraints",
    "cognitive_trap",
    "hidden_payoff",
)

# Заготовки гипотез. Их больше, чем нужно одному рою: распределение по категориям
# свободное, поэтому категория берёт столько версий, сколько требует контекст.
SWARM_TEMPLATES: dict[str, tuple[tuple[str, str], ...]] = {
    "root_reframing": (
        (
            "Запрос — фасад, а не задача",
            "Формулировка может описывать следствие, а не корень: сначала проверяется, не решается ли совсем другая проблема под удобным названием.",
        ),
        (
            "Корень выше по течению",
            "Поломка может начинаться раньше заявленной темы — в ресурсе, доходах или здоровье; тогда любой план по фасаду не выполняется.",
        ),
        (
            "Симптом выбран вместо причины",
            "Человек называет тему, которую готов обсуждать, а не ту, что реально держит ситуацию. Это способ не начинать с базы.",
        ),
        (
            "Что держит выживание прямо сейчас",
            "Корень может быть в текущем обеспечении: пока неясно, за счёт чего всё держится, решение про будущее строится на неизвестном ресурсе.",
        ),
        (
            "Абстрактный план как способ не начинать",
            "Обещание будущего действия заменяет конструкцию: нет механизма, срока и цены, поэтому проверять нечего.",
        ),
        (
            "Цена смены рамки",
            "Признать корень не в теме запроса — значит отказаться от привычного объяснения и заново договориться о том, кто за что отвечает.",
        ),
        (
            "Иллюзорный рычаг",
            "Выбранный способ решения может не влиять на причину: усилия уходят в то, что уже не держит ситуацию.",
        ),
        (
            "Фундамент обрушен раньше решения",
            "Истощение или ресурсный дефицит объясняют остановку лучше, чем характер и мотивация: сначала восстанавливается база.",
        ),
    ),
    "economics_and_resources": (
        (
            "Экономика решения не сходится с текущим запасом",
            "Цена входа и срок до первого дохода не сопоставлены с запасом: проверяется, на каком месяце конструкция физически ломается.",
        ),
        (
            "Доход строится на одном клиенте или одном канале",
            "Вся выручка зависит от одного источника, поэтому любой сбой там останавливает всё остальное — это риск концентрации, а не мотивации.",
        ),
        (
            "Время продаётся дешевле, чем стоит исполнение",
            "Часы уходят в работу, которая не создаёт оплачиваемый результат: проверяется, какая именно деятельность съедает ресурс без отдачи.",
        ),
        (
            "Обязательства зафиксированы, а доход плавающий",
            "Постоянные платежи выше устойчивой части дохода: подушка тает быстрее, чем появляется новый контракт.",
        ),
        (
            "Цена ошибки больше цены проверки",
            "Решение подано как необратимое, хотя тест стоит дешевле: проверяется, почему маленькая проверка не сделана до большой ставки.",
        ),
        (
            "Ресурс считается бесконечным, пока не кончился",
            "Нет правила остановки по деньгам и времени: проект может продолжаться за счёт заёмного ресурса без точки пересмотра.",
        ),
        (
            "Доход и статус перепутаны в расчёте",
            "Решение выбирается по обещанному статусу, а не по денежному потоку: проверяется, какая цифра реально закрывает базовые расходы.",
        ),
        (
            "Запас из чужого ресурса снимает срочность",
            "Пока базовые расходы закрывает другой человек или накопления, рынок не даёт сигнала: проверяется, когда этот источник иссякнет.",
        ),
    ),
    "strategy_and_mechanics": (
        (
            "Лечишь симптом, причина в системе",
            "Меняется тактика, а не правило, которое её порождает: обстоятельства быстро возвращают ситуацию в исходную точку.",
        ),
        (
            "Одна и та же тактика третий круг",
            "Повторяется ход, который уже не сработал, только настойчивее — и результат воспроизводится тот же.",
        ),
        (
            "Рычаг выбран не тот",
            "Сила приложена там, где нет сопротивления: усилия уходят в подготовку и обсуждение, а не в точку, где решение реально меняется.",
        ),
        (
            "Нет проверяемого следующего шага",
            "План существует как настроение: в нём нет действия с датой, критерием и ценой провала, поэтому его нельзя выполнить.",
        ),
        (
            "Переговоры идут не с тем человеком",
            "Обсуждается тот, кто не принимает решение: разговор ведётся ради облегчения, а не ради результата.",
        ),
        (
            "Ставка на необратимость без теста",
            "Выбор поставлен как «всё или ничего», поэтому не делается: маленькой проверки, снижающей цену входа, в плане нет.",
        ),
        (
            "Энергия уходит в подготовку",
            "Бесконечная подготовка даёт ощущение движения и снимает тревогу, но не производит ни одного рыночного сигнала.",
        ),
        (
            "Оптимизируешь там, где нечего оптимизировать",
            "Улучшается то, что уже работает, потому что настоящее решение требует отказаться от вложенного.",
        ),
    ),
    "risk_and_constraints": (
        (
            "Срок и обязательства не оставляют права на ошибку",
            "Дедлайн по деньгам или обязательствам сжимает окно проверки: проверяется, сколько недель реально есть до точки невозврата.",
        ),
        (
            "Среда не принимает выбранный формат",
            "Рынок, город или отрасль могут не покупать это предложение: проверяется спрос на конкретный формат, а не вера в него.",
        ),
        (
            "Здоровье и выносливость не учтены в плане",
            "Темп держится на переработке: проверяется, что произойдёт с планом после первой болезни или вынужденной паузы.",
        ),
        (
            "Юридические и семейные ограничения сильнее плана",
            "Есть обязательства, которые нельзя пересмотреть в одиночку: проверяется, кто в системе имеет право вето.",
        ),
        (
            "Один провал обнуляет весь запас",
            "Нет разделения базовых денег и денег на риск: проверяется, чем платятся аренда и еда, если тест провален.",
        ),
        (
            "Окно рынка закрывается быстрее, чем идёт решение",
            "Пауза кажется безопасной, но окно спроса может сужаться: проверяется, какая возможность исчезает, пока ничего не выбрано.",
        ),
        (
            "Инфраструктура не выдерживает масштаб",
            "Решение рассчитано на гигантский объём, а базовые процессы не готовы: проверяется узкое место, которое ломается первым.",
        ),
        (
            "Риск перенесён на близкого человека",
            "Цена ошибки оплачивается не автором решения: проверяется, кто реально несёт последствия и что он об этом думает.",
        ),
    ),
    "cognitive_trap": (
        (
            "Ждёшь момента, которого не будет",
            "«Не тот момент» — способ не признавать страх: критерий готовности сформулирован так, что его нельзя достичь.",
        ),
        (
            "Называешь страх расчётом",
            "Расчёт без чисел — это тревога в деловом костюме: аргументы звучат рационально, но не проверяются и не заканчиваются решением.",
        ),
        (
            "Ответственность отдана обстоятельствам",
            "Страдательный залог и «так вышло» прячут авторство: ситуация описывается как погода, а не как череда твоих решений.",
        ),
        (
            "Требуешь гарантий до старта",
            "Пока нет гарантии, что не провалишься, шаг не делается; гарантии не существует, поэтому решение заморожено навсегда.",
        ),
        (
            "Сравниваешь тыл с чужим фасадом",
            "Мерка — витрина чужих результатов: на таком сравнении любой собственный шаг выглядит недостаточным.",
        ),
        (
            "Держишься за образ разумного человека",
            "Признать проблему — значит признать, что предыдущие годы были ошибкой. Проще сохранить версию, где всё под контролем.",
        ),
        (
            "Обесцениваешь то, что получается",
            "Работающее объявляется несерьёзным, чтобы не проверять его на прочность и не узнать реальный потолок.",
        ),
        (
            "Прошлый провал стал объяснением",
            "Один опыт превращён в закон природы: «у меня так всегда» экономит решение, но закрывает доступ к новым данным.",
        ),
    ),
    "hidden_payoff": (
        (
            "Проблема защищает от одного разговора",
            "Пока не решено, не нужно говорить то, что может разрушить отношения. Симптом удобнее, чем разговор.",
        ),
        (
            "«Ещё не решил» снимает ответственность",
            "Неопределённость даёт отсрочку от вины и права требовать: выбор отложен не из-за информации, а из-за последствий.",
        ),
        (
            "Конфликт из другой сферы перенесён сюда",
            "Настоящая борьба идёт не в этой теме: здесь разыгрывается то, что невозможно сказать там, где заперто.",
        ),
        (
            "Сохраняешь проблему, чтобы сохранить отношения",
            "Решить — значит изменить баланс в паре или семье: цена решения измеряется не деньгами, а чужим недовольством.",
        ),
        (
            "Усталость как легальный отказ",
            "Ресурс объявлен исчерпанным раньше, чем кончился: это социально приемлемая форма «я не буду», за которую не наказывают.",
        ),
        (
            "Роль жертвы обстоятельств даёт внимание",
            "Жалоба приносит поддержку, которую иначе пришлось бы просить прямо. Выздоровление отняло бы этот канал.",
        ),
        (
            "Держишь паузу, чтобы не выбирать себя",
            "Любое решение требует поставить свои интересы выше чужих ожиданий — пауза избавляет от этого выбора.",
        ),
        (
            "Успех страшнее провала",
            "Победа обяжет соответствовать и повторить; провал разрешён и понятен, поэтому выбирается неявно.",
        ),
    ),
}

SWARM_TOTAL_RE = re.compile(r"total_count:\s*(\d+)")
CONTEXT_JSON_RE = re.compile(r"##\s*ФИНАЛЬНЫЙ КОНТЕКСТ \(JSON\)\s*\n(\{.*?\})\n\s*\n##", re.DOTALL)
ACTIVE_JSON_RE = re.compile(r"##\s*АКТИВНЫЕ ГИПОТЕЗЫ \(JSON\)\s*\n(\[.*?\])\n\s*\n##", re.DOTALL)
HISTORY_JSON_RE = re.compile(r"##\s*ИСТОРИЯ ЗОНДОВ \(JSON\)\s*\n(\[.*?\])\n\s*\n##", re.DOTALL)
PROBE_JSON_RE = re.compile(r"##\s*ЗОНД \(JSON\)\s*\n(\{.*?\})\n\s*\n##", re.DOTALL)
ANSWER_JSON_RE = re.compile(r"##\s*ОТВЕТ ПОЛЬЗОВАТЕЛЯ \(JSON\)\s*\n(\{.*?\})\n\s*\n##", re.DOTALL)
STEP_RE = re.compile(r"step:\s*(\d+)")


def _json_block(pattern: re.Pattern[str], text: str, fallback):
    match = pattern.search(text)
    if not match:
        return fallback
    try:
        return json.loads(match.group(1))
    except json.JSONDecodeError:
        return fallback


def _clip_text(text: str, limit: int) -> str:
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) <= limit:
        return text
    return text[: limit + 1].rsplit(" ", 1)[0].rstrip(" ,;:—-") or text[:limit]


def _mock_long_hypothesis_title(short: str, description: str) -> str:
    """Мок-заголовок в том же формате, что требует промпт: 10–30 слов, механизм → тупик."""
    words = f"{short}. {description}".replace("\n", " ").split()
    words = [word for word in words if word]
    if len(words) > 30:
        words = words[:30]
    if len(words) < 10:
        words.extend("и это удерживает текущий тупик, пока механизм приносит скрытую выгоду".split())
    text = " ".join(words[:30]).strip(" ,;:—-")
    return text[:360].strip()


def _swarm_weight_profile(context: dict[str, Any], profile: dict[str, Any]) -> dict[str, int]:
    """Релевантность шести категорий для контекста. Это веса, а не квоты."""
    weights = {
        "root_reframing": 4,
        "economics_and_resources": 0,
        "strategy_and_mechanics": 2,
        "risk_and_constraints": 2,
        "cognitive_trap": 0,
        "hidden_payoff": 0,
    }
    verified = context.get("verified_constraints") or context.get("confirmed_constraints") or []
    verified_text = " ".join(
        " ".join(str(answer) for answer in (entry.get("answers") or []))
        for entry in verified
        if isinstance(entry, dict)
    )
    frame = f"{context.get('situation_framing') or ''} {context.get('domain') or ''} {verified_text}".lower()
    money_markers = (
        "доход", "зарплат", "аренд", "иждивен", "деньг", "финанс", "бюджет", "накоплен",
        "подушк", "кредит", "долг", "бизнес", "клиент", "выручк", "работ",
    )
    if any(marker in frame for marker in money_markers):
        weights["economics_and_resources"] += 5
    if str(context.get("stuck_type") or "") == "resource_exhaustion":
        weights["economics_and_resources"] += 3

    anomalies = [item for item in (context.get("structural_anomalies") or []) if isinstance(item, dict)]
    if anomalies:
        weights["root_reframing"] += 2
        weights["risk_and_constraints"] += 1
    if str(context.get("urgency") or "") in {"high", "critical"}:
        weights["risk_and_constraints"] += 1
    if verified:
        weights["risk_and_constraints"] += 2

    not_provided_text = " ".join(
        f"{item.get('parameter', '')} {item.get('field', '')}"
        for item in (context.get("not_provided") or [])
        if isinstance(item, dict)
    ).lower()
    if any(key in not_provided_text for key in ("подушк", "runway", "финанс", "деньг", "доход")):
        weights["economics_and_resources"] += 1

    contradictions = [
        item
        for item in (profile.get("contradictions_and_defenses") or [])
        if isinstance(item, dict) and item.get("status", "active") == "active"
    ]
    contradictions += [
        item for item in (context.get("contradictions_in_play") or []) if isinstance(item, dict)
    ]
    if contradictions:
        weights["cognitive_trap"] += 2
        if any(int(item.get("evidence_count") or 0) >= 2 for item in contradictions):
            weights["cognitive_trap"] += 2
        weights["hidden_payoff"] += 1

    blind_spots = [item for item in (profile.get("blind_spots") or []) if isinstance(item, dict)]
    if blind_spots:
        weights["hidden_payoff"] += 3
    if context.get("self_reported_admissions"):
        weights["hidden_payoff"] += 1
    if "avoidance" in str(context.get("stuck_type") or ""):
        weights["cognitive_trap"] += 1
    return weights


def _allocate_categories(total: int, weights: dict[str, int]) -> dict[str, int]:
    """Делит total гипотез по релевантности без квот: категория может получить ноль."""
    available = [name for name in SWARM_SLICES if weights.get(name, 0) > 0]
    if not available:
        available = ["root_reframing"]
    caps = {name: min(len(SWARM_TEMPLATES[name]), total) for name in available}
    counts = {name: 0 for name in available}
    for _ in range(total):
        candidates = [name for name in available if counts[name] < caps[name]]
        if not candidates:
            break
        # Пропорционально весу, но каждая следующая версия категории стоит дороже:
        # так маленький, но реальный сигнал получает место, а квота «поровну» не возникает.
        choice = max(
            candidates,
            key=lambda name: (weights[name] / (counts[name] + 1), -SWARM_SLICES.index(name)),
        )
        counts[choice] += 1
    return counts


def _swarm_payload(user_prompt: str) -> dict[str, Any]:
    total_match = SWARM_TOTAL_RE.search(user_prompt)
    total = int(total_match.group(1)) if total_match else 12

    context = _json_block(CONTEXT_JSON_RE, user_prompt, {})
    profile = _extract_profile(user_prompt)
    contradictions = profile.get("contradictions_and_defenses") or []
    blind_spots = profile.get("blind_spots") or []
    counts = _allocate_categories(total, _swarm_weight_profile(context, profile))

    hypotheses: list[dict[str, Any]] = []
    for slice_index, slice_key in enumerate(SWARM_SLICES):
        templates = SWARM_TEMPLATES[slice_key]
        for idx in range(counts.get(slice_key, 0)):
            title, description = templates[idx % len(templates)]
            anchor: str | None = None
            if slice_key == "cognitive_trap" and contradictions:
                anchor = f"contradictions_and_defenses.{contradictions[idx % len(contradictions)].get('id', 'C1')}"
            elif slice_key == "hidden_payoff" and blind_spots:
                anchor = f"blind_spots.{blind_spots[idx % len(blind_spots)].get('id', 'B1')}"
            priority = 9 - ((idx + slice_index * 2) % 5)
            hypotheses.append(
                {
                    "slice": slice_key,
                    "title": title,
                    "description": description,
                    "initial_priority": priority,
                    "profile_anchor": anchor,
                }
            )

    # Открытые аномалии — материал корневой категории. Не квота: хотя бы одна
    # корневая версия обязана назвать механизм аномалии, если она вообще есть.
    anomalies = [
        item
        for item in (context.get("structural_anomalies") or [])
        if isinstance(item, dict) and item.get("anomaly")
    ]
    root = [h for h in hypotheses if h["slice"] == "root_reframing"]
    if anomalies and root:
        anomaly = anomalies[0]
        root[0]["description"] = (
            f"{root[0]['description']} Проверяется аномалия: {anomaly['anomaly']}"
        )[:600]

    # Закрытые в парадоксах факты не могут снова звучать как «ресурс не назван».
    resolved = [item for item in (context.get("resolved_anomalies") or []) if isinstance(item, dict)]
    if resolved:
        deeper = (
            (
                "Названный источник ресурса уже вскрыт, поэтому пауза держится на цене выхода",
                "Источник базовой жизни известен из свободного ответа: проверяется не факт, а то, "
                "что он защищает и какую цену придётся оплатить при выходе.",
            ),
            (
                "Опора на чужой ресурс снимает срочность, потому что решение можно не оплачивать",
                "Пока базовый ресурс приходит от другого человека, цена выхода отложена: проверяется, "
                "какой разговор или потеря статуса удерживают эту конструкцию.",
            ),
            (
                "Названная поддержка превращает паузу в договорённость, а не в тупик",
                "Факт о помощи уже установлен: версия проверяет, какие обязательства он создаёт и почему "
                "нельзя просто начать действовать без пересмотра ролей.",
            ),
            (
                "Вскрытый доход меняет расчёт, но не снимает страх потерять базу",
                "Деньги больше не неизвестность: проверяется, почему наличие опоры не отменяет страх "
                "первого шага и кто в этой системе платит за ошибку.",
            ),
        )
        for index, hypothesis in enumerate(root):
            marker = f"{hypothesis['title']} {hypothesis['description']}".lower()
            # Первая корневая версия всегда идёт на этаж глубже: вскрытый факт нельзя
            # снова продавать как неизвестность, даже если категория получила один слот.
            if index == 0 or any(word in marker for word in ("выжив", "ресурс", "доход", "фундамент", "неизвест")):
                title, description = deeper[index % len(deeper)]
                hypothesis["title"] = title
                hypothesis["description"] = description

    # Пропуски калибровки — неизвестность, а не ноль: не утверждаем «денег нет».
    not_provided = context.get("not_provided") or []
    np_text = " ".join(
        f"{item.get('parameter', '')} {item.get('field', '')}"
        for item in not_provided
        if isinstance(item, dict)
    ).lower()
    if any(key in np_text for key in ("подушк", "runway", "финанс", "деньг", "plan_b", "downside", "план б")):
        target = next(
            (
                hypothesis
                for hypothesis in hypotheses
                if hypothesis["slice"] in {"root_reframing", "economics_and_resources"}
                and any(word in hypothesis["title"].lower() for word in ("запас", "доход", "ресурс", "деньг"))
            ),
            None,
        )
        if target is not None:
            target["title"] = "Запас может быть меньше цены ошибки"
            target["description"] = (
                "Ты не указал финансовую подушку (NOT_PROVIDED_BY_USER): это неизвестность, а не ноль. "
                "Версия проверяет, хватает ли запаса на один заход."
            )

    for hypothesis in hypotheses:
        hypothesis["title"] = _mock_long_hypothesis_title(hypothesis["title"], hypothesis["description"])

    domain = str(context.get("domain") or "решение")
    used_categories = len({h["slice"] for h in hypotheses})
    return {
        "swarm_note": (
            f"Рой разложен на {len(hypotheses)} версий по {used_categories} из 6 категорий: "
            f"в домене «{domain}» квот нет — уверенности независимы, несколько факторов могут "
            "подтвердиться одновременно, но воронка обязана проверить и неудобные версии."
        ),
        "hypotheses": hypotheses,
    }


def _probe_payload(user_prompt: str) -> dict[str, Any]:
    step_match = STEP_RE.search(user_prompt)
    step = int(step_match.group(1)) if step_match else 1
    active = _json_block(ACTIVE_JSON_RE, user_prompt, [])
    if not isinstance(active, list) or not active:
        raise RuntimeError("mock probe: no active hypotheses in prompt")
    living = sorted(active, key=lambda h: float(h.get("weight") or 0), reverse=True)
    history = _json_block(HISTORY_JSON_RE, user_prompt, [])
    asked = {str(item.get("question", "")).strip() for item in history if isinstance(item, dict)}
    context = _json_block(CONTEXT_JSON_RE, user_prompt, {})

    # Короткая воронка: Зонд 1 — карточки на широкий механизм, Зонд 2 — прямая развилка
    # по верхней версии. Широту второму зонду даёт sweep в вердиктах, а не тип карточки.
    cards_probe = len(living) >= 3 and step % 2 == 1
    if cards_probe:
        # Анти-фасадный зонд: пока в контексте есть структурные аномалии или живые версии
        # корневого среза, один из первых двух зондов обязан проверять именно корень,
        # а не тему запроса. Карточки — про механизм, а не про житейскую осторожность.
        facade_cards = _anti_facade_cards(context, living)
        if step <= 2 and not asked and facade_cards:
            question = "Что из этого объясняет, почему ситуация держится именно так — без варианта «всё понемногу»?"
            return {
                "probe_type": "provocation_cards",
                "question": question,
                "why_this_split": (
                    "Проверяется корень и ложный фасад: сначала выясняется механизм аномалии "
                    "(откуда деньги, что за «рывок», где поломка выше по течению), а уже потом тема запроса."
                ),
                "target_hypothesis_ids": [hid for _, hid in facade_cards],
                "options": [
                    {
                        "id": f"root_{index + 1}",
                        "label": label,
                        "target_hypothesis_ids": [hid],
                        "linked_hypothesis_ids": [hid],
                    }
                    for index, (label, hid) in enumerate(facade_cards)
                ],
            }

        # Эмпирика прежде метафор: зонд обязан проверить твёрдые факты — шаги и цифры,
        # а не психологические образы. Карточки жёсткие и проверяемые, без трюизмов.
        empirical_asked = any("реальные шаги" in question for question in asked)
        empirical = step <= 3 and not empirical_asked and _empirical_relevant(context)
        if empirical:
            targets = _empirical_targets(living)
            question = "Что из этого — правда про реальные шаги и цифры, без самооценок и планов?"
            return {
                "probe_type": "provocation_cards",
                "question": question,
                "why_this_split": (
                    "Сначала проверяются твёрдые факты: были ли реальные шаги и цифры. "
                    "Без этой базы психологические версии проверять бессмысленно."
                ),
                "target_hypothesis_ids": [str(item.get("id")) for item in targets],
                "options": [
                    {
                        "id": f"fact_{index + 1}",
                        "label": label,
                        "target_hypothesis_ids": [str(item.get("id"))],
                        "linked_hypothesis_ids": [str(item.get("id"))],
                    }
                    for index, (label, item) in enumerate(zip(EMPIRICAL_CARDS, targets))
                ],
            }
        question = "Что из этого ближе к правде, даже если признавать неприятно?"
        if step > 1:
            question = "Какой из этих механизмов реально держит ситуацию — без варианта «всё понемногу»?"
        if question in asked:
            question = "Что из перечисленного ты бы стал отрицать первым?"
        options = [
            {
                "id": f"card_{index + 1}",
                "label": str(card.get("title", ""))[:180],
                "target_hypothesis_ids": [str(card.get("id"))],
                "linked_hypothesis_ids": [str(card.get("id"))],
            }
            for index, card in enumerate(living[:3])
        ]
        return {
            "probe_type": "provocation_cards",
            "question": question,
            "why_this_split": (
                "Три сильнейшие версии проверяются напрямую: выбор карточки подтверждает один механизм "
                "и ослабляет только те, что были предложены в этом же зонде."
            ),
            "target_hypothesis_ids": [str(card.get("id")) for card in living[:3]],
            "options": options,
        }

    target = living[0]
    target_title = _clip_text(str(target.get("title", "")), 170).lower().rstrip(" .")
    question = f"Проверяем дерзкую версию: {target_title}. Это про тебя?"
    if question in asked:
        question = f"Ставим на то, что главное — «{target_title}». Попал?"
    return {
        "probe_type": "direct_fork",
        "question": question,
        "why_this_split": "Лидер по весу проверяется напрямую: один ответ либо подтверждает его, либо сносит.",
        "target_hypothesis_ids": [str(target.get("id"))],
        "options": [
            {
                "id": oid,
                "label": label,
                "target_hypothesis_ids": [str(target.get("id"))],
                "linked_hypothesis_ids": [str(target.get("id"))],
            }
            for oid, label in (("hit", "Попал в точку"), ("partial", "Частично"), ("miss", "Вообще мимо"))
        ],
    }


# Карточки анти-фасадного зонда: проверяют механизм аномалии, а не житейскую очевидность.
ANTI_FACADE_CARDS: tuple[str, ...] = (
    "Доход ноль только на бумаге: деньги приходят из источника, который не назван",
    "Сначала обрушилась база — деньги, здоровье или семья, — а не выбор темы",
    "«Рывок» — это способ не начинать: механизма нет, есть только обещание будущего",
)

# Если источник ресурса уже вскрыт, карточки спрашивают о цене и роли, а не о неизвестности.
RESOLVED_ANTI_FACADE_CARDS: tuple[str, ...] = (
    "Названный источник ресурса не отменяет паузу: её держит цена выхода, а не нехватка денег",
    "Опора на чужой ресурс создаёт обязательство, из-за которого нельзя просто начать действовать",
    "«Рывок» обещает будущее, но не называет разговор или потерю, которую придётся оплатить",
)


def _anti_facade_cards(context: dict[str, Any], living: list[dict[str, Any]]) -> list[tuple[str, str]]:
    """Корневые карточки: привязка к аномалиям и срезу «корень», а не к теме запроса."""
    anomalies = context.get("structural_anomalies") or []
    root = [item for item in living if item.get("slice") == "root_reframing"]
    pool = root or living
    if not anomalies and not root:
        return []
    labels: list[str] = []
    for anomaly in anomalies:
        text = str(anomaly.get("anomaly") or "").lower()
        if "доход" in text and "нулев" in text:
            labels.append("Доход ноль только на бумаге: деньги приходят из источника, который не назван")
        elif "абстракт" in text or "рывок" in text:
            labels.append("«Рывок» — это способ не начинать: механизма нет, есть только обещание будущего")
        elif "фундамент" in text or "истощ" in text:
            labels.append("Сначала обрушилась база — деньги, здоровье или семья, — а не выбор темы")
    resolved = bool(context.get("resolved_anomalies"))
    fallbacks = RESOLVED_ANTI_FACADE_CARDS if resolved else ANTI_FACADE_CARDS
    for label in fallbacks:
        if len(labels) >= 3:
            break
        if label not in labels:
            labels.append(label)
    ordered: list[str] = []
    for item in pool + [item for item in living if item not in pool]:
        hid = str(item.get("id"))
        if hid and hid not in ordered:
            ordered.append(hid)
    if len(ordered) < 3:
        return []
    return list(zip(labels[:3], ordered[:3]))


# Твёрдые факты вместо метафор: зонд проверяет реальные шаги и цифры.
EMPIRICAL_CARDS: tuple[str, ...] = (
    "Никому не показывал результат: проверки на реальных людях не было",
    "Показывал единицам, твёрдых цифр и отказов нет",
    "Показывал десяткам, есть цифры: сколько дошли, сколько заплатили",
)


MARKET_DOMAIN_WORDS: tuple[str, ...] = (
    "найм",
    "работ",
    "продукт",
    "проект",
    "бизнес",
    "карьер",
    "деньг",
    "финанс",
    "зарплат",
    "клиент",
    "продаж",
    "стартап",
    "фрилан",
    "подработ",
    "доход",
)


def _empirical_relevant(context: dict[str, Any]) -> bool:
    """Твёрдые факты о рынке уместны только там, где есть продукт, деньги или работа."""
    tags = context.get("domain_tags") or []
    text = " ".join(
        [str(context.get("domain") or ""), str(context.get("situation_framing") or "")]
        + [str(tag) for tag in tags if isinstance(tag, str)]
    ).lower()
    return any(word in text for word in MARKET_DOMAIN_WORDS)


def _empirical_targets(living: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Три живые гипотезы для эмпирических карточек: сначала реальность и механика."""
    preferred = [h for h in living if h.get("slice") in ("root_reframing", "strategy_and_mechanics")]
    ordered = preferred + [h for h in living if h not in preferred]
    return ordered[:3]


def _match_hypotheses_by_text(text: str, active: list[dict[str, Any]], limit: int = 2) -> list[str]:
    """Какому механизму соответствует свободный текст: пересечение стемов с заголовком/описанием."""
    text_stems = _stems(text)
    if not text_stems:
        return []
    scored: list[tuple[int, str]] = []
    for item in active:
        hid = str(item.get("id"))
        body_stems = _stems(f"{item.get('title', '')} {item.get('description', '')}")
        overlap = len(text_stems & body_stems)
        if overlap >= 2:
            scored.append((overlap, hid))
    scored.sort(reverse=True)
    return [hid for _, hid in scored[:limit]]


def _card_links(option: dict[str, Any]) -> list[str]:
    """Кого представляет карточка: новое linked-поле, иначе старое target-поле."""
    linked = [str(hid) for hid in (option.get("linked_hypothesis_ids") or [])]
    return linked or [str(hid) for hid in (option.get("target_hypothesis_ids") or [])]


NEW_FACT_WORDS: tuple[str, ...] = (
    "показ",
    "юзер",
    "польз",
    "клиент",
    "плат",
    "продаж",
    "оплат",
    "звон",
    "заявк",
    "люд",
    "лендинг",
    "тест",
)


def _mutated_hypotheses(user_prompt: str) -> list[dict[str, Any]]:
    """Мутация роя: новый эмпирический факт в свободном ответе рождает 0–2 новые версии."""
    answer = _json_block(ANSWER_JSON_RE, user_prompt, {})
    free_text = str(answer.get("free_text") or "").strip()
    lowered = free_text.lower()
    if len(free_text) < 15 or not re.search(r"\d", free_text):
        return []
    market_fact = any(word in lowered for word in NEW_FACT_WORDS)
    zero_payers = market_fact and any(
        token in lowered for token in ("0 плат", "0 оплат", "ноль плат", "нет плат", "не плат", "ни одного плат")
    )
    if market_fact:
        mutants: list[dict[str, Any]] = [
            {
                "slice": "strategy_and_mechanics",
                "title": "Продукт решает бесплатную боль, но не конвертируется в деньги",
                "description": (
                    "Новый факт показывает: люди доходят до продукта, но не платят. "
                    "Значит проблема не в идее, а в отсутствии платного оффера и цены."
                ),
            }
        ]
        if zero_payers:
            mutants.append(
                {
                    "slice": "strategy_and_mechanics",
                    "title": "Проверка рынка упёрлась в продажи, а не в продукт",
                    "description": (
                        "Показы были, платящих ноль: узкое место — путь от интереса до оплаты "
                        "и отсутствие прямого предложения купить."
                    ),
                }
            )
        return mutants
    if any(word in lowered for word in ("кредит", "долг", "доход", "зарплат", "платёж", "платеж", "руб", "₽")):
        return [
            {
                "slice": "strategy_and_mechanics",
                "title": "Цифры из ответа меняют цену ошибки",
                "description": (
                    "Названные суммы сдвигают допустимый риск: запас и обязательства надо считать "
                    "по новым цифрам, а не по прежним допущениям."
                ),
            }
        ]
    return []


MARKET_STEMS: tuple[str, ...] = ("провер", "рынок", "спрос", "продаж", "показ", "клиент")


def _reevaluate_for_new_fact(user_prompt: str, verdicts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Новый факт требует переоценки всего роя: связанные с рынком версии получают сигнал."""
    active = _json_block(ACTIVE_JSON_RE, user_prompt, [])
    if not isinstance(active, list):
        return verdicts
    known = {str(item.get("hypothesis_id")) for item in verdicts if isinstance(item, dict)}
    for item in active:
        if not isinstance(item, dict):
            continue
        hid = str(item.get("id"))
        body = f"{item.get('title', '')} {item.get('description', '')}".lower()
        if hid in known or not any(stem in body for stem in MARKET_STEMS):
            continue
        verdicts.append(
            {
                "hypothesis_id": hid,
                "verdict": "support_soft",
                "note": "Новый факт о рынке подтверждает направление этой версии",
            }
        )
        if len(verdicts) >= 6:
            break
    return verdicts


def _verdicts_payload(user_prompt: str) -> dict[str, Any]:
    payload = _verdicts_core(user_prompt)
    mutants = _mutated_hypotheses(user_prompt)
    payload.setdefault("mutated_hypotheses", mutants)
    if mutants:
        payload["verdicts"] = _reevaluate_for_new_fact(user_prompt, list(payload.get("verdicts") or []))
    return payload


def _verdicts_core(user_prompt: str) -> dict[str, Any]:
    probe = _json_block(PROBE_JSON_RE, user_prompt, {})
    answer = _json_block(ANSWER_JSON_RE, user_prompt, {})
    probe_type = str(probe.get("probe_type") or "provocation_cards")
    targets = [str(hid) for hid in (probe.get("target_hypothesis_ids") or [])]
    options = probe.get("options") or []
    chosen = [str(oid) for oid in (answer.get("option_ids") or [])]
    free_text = str(answer.get("free_text") or "").strip()
    nothing_fits = bool(answer.get("nothing_fits"))
    active = _json_block(ACTIVE_JSON_RE, user_prompt, [])
    if not isinstance(active, list):
        active = []
    active = [item for item in active if isinstance(item, dict)]

    verdicts: list[dict[str, Any]] = []

    def add(hypothesis_id: str, verdict: str, note: str) -> None:
        if hypothesis_id and all(item["hypothesis_id"] != hypothesis_id for item in verdicts):
            verdicts.append({"hypothesis_id": hypothesis_id, "verdict": verdict, "note": note})

    def sweep() -> None:
        """Широкий круг: за один зонд задевается ~50% активных версий по всем срезам.

        Верхний вес каждого среза защищён, чтобы срез не исчезал из досье целиком;
        остальные получают refute_soft — иначе десятки версий остаются с дельтой 0.0%.
        """
        # первый ответ задевает половину роя; второй зонд — точечная развилка, а широту
        # ему добавляет детерминированный guard, чтобы итог не превысил 40–60%.
        if int(probe.get("step") or 1) > 1:
            return
        target = (
            max(1, (len(active) + 1) // 2)
            if len(active) <= 6
            else max(1, (len(active) * 3 + 9) // 7)
        )
        touched = {str(item["hypothesis_id"]) for item in verdicts if item["verdict"] != "neutral"}
        need = max(0, target - len(touched))
        if need == 0:
            return
        protected: set[str] = set()
        by_slice: dict[str, list[dict[str, Any]]] = {}
        for item in active:
            by_slice.setdefault(str(item.get("slice")), []).append(item)
        protect_per_category = 2 if len(active) >= 12 else 1
        for items in by_slice.values():
            ranked = sorted(
                items,
                key=lambda item: float(item.get("weight") or item.get("confidence") or 0),
                reverse=True,
            )
            protected.update(str(item.get("id")) for item in ranked[:protect_per_category])
        candidates = [
            item
            for item in active
            if str(item.get("id")) not in protected and str(item.get("id")) not in touched
        ]
        candidates.sort(key=lambda item: float(item.get("weight") or item.get("confidence") or 0))
        for item in candidates:
            if need == 0:
                break
            before = len(verdicts)
            weight = float(item.get("weight") or item.get("confidence") or 0)
            add(
                str(item.get("id")),
                "refute_hard" if weight >= 0.35 else "refute_soft",
                "Зонд проверял другую ось: этот механизм ответом не подтверждён",
            )
            if len(verdicts) > before:
                need -= 1

    if nothing_fits:
        if probe_type == "provocation_cards":
            for option in options:
                for hid in _card_links(option):
                    add(hid, "refute_hard", "Ни одна карточка не подошла: предложенные механизмы отвергнуты")
            sweep()
            return {
                "read": "Ни одна карточка не подошла: все предложенные механизмы отвергнуты, ось раскола нужно менять.",
                "verdicts": verdicts,
                "next_focus": "сменить ось раскола — предложенные механизмы не объясняют ситуацию",
            }
        for hid in targets:
            add(hid, "refute_hard", "Развилка промахнулась: проверяемая версия отвергнута")
        sweep()
        return {
            "read": "Ни один вариант не подошёл: развилка промахнулась мимо реальной причины.",
            "verdicts": verdicts,
            "next_focus": "сменить ось раскола — проверенные механизмы не объясняют ситуацию",
        }

    if probe_type == "provocation_cards":
        offered: dict[str, str] = {}
        for option in options:
            for hid in _card_links(option):
                offered.setdefault(hid, str(option.get("id")))
        chosen_links = {hid for option in options if str(option.get("id")) in chosen for hid in _card_links(option)}

        if not chosen:
            # «свой вариант»: карточки отвергнуты, текст может подтвердить часть роя
            for hid in offered:
                if hid in chosen_links:
                    continue
                add(hid, "refute_soft", "Пользователь написал свой вариант вместо карточек")
            matched = _match_hypotheses_by_text(free_text, active, limit=2)
            for hid in matched:
                if hid not in chosen_links:
                    add(hid, "support_soft", "Свой текст пользователя совпал с этим механизмом")
            sweep()
            read = "Пользователь отверг все карточки и сформулировал свой вариант"
            if free_text:
                read += f": «{free_text[:80]}»"
            return {
                "read": read + ". Предложенные механизмы ослабли, сигнал ушёл по тексту.",
                "verdicts": verdicts,
                "next_focus": "проверить версию из свободного текста напрямую",
            }

        chosen_labels: list[str] = []
        for option in options:
            if str(option.get("id")) in chosen:
                chosen_labels.append(str(option.get("label", "")))
        for hid in offered:
            if hid in chosen_links:
                add(hid, "support_hard", "Выбранная карточка прямо указывает на этот механизм")
            else:
                linked = next(
                    (item for item in active if str(item.get("id")) == hid),
                    {},
                )
                weight = float(linked.get("weight") or linked.get("confidence") or 0)
                add(
                    hid,
                    "refute_hard" if weight >= 0.35 else "refute_soft",
                    "Карточку не выбрали — механизм отклонён в пользу другого",
                )
        sweep()
        labels = "; ".join(chosen_labels)[:160]
        read = f"Выбрано: «{labels}». Карточки-конкуренты ослабли, выбранный механизм подтверждён."
        if free_text:
            read += f" Свой текст: «{free_text[:80]}»."
        return {"read": read, "verdicts": verdicts, "next_focus": "проверить оставшуюся верхнюю гипотезу напрямую"}

    # direct_fork: цели берутся из самого зонда
    targets = targets or [hid for option in options for hid in _card_links(option)]
    targets = list(dict.fromkeys(targets))
    chosen_set = set(chosen)
    matched = _match_hypotheses_by_text(free_text, active, limit=2) if free_text else []

    if "hit" in chosen_set:
        for hid in targets:
            add(hid, "support_hard", "Пользователь подтвердил развилку")
        read = "Пользователь попал в точку: проверяемая версия подтверждена."
    elif "miss" in chosen_set:
        for hid in targets:
            add(hid, "refute_hard", "Пользователь отверг развилку целиком")
        read = "Развилка промахнулась: проверяемая версия отвергнута."
    else:
        # «Частично»: буст только тому, что подтверждает текст, цель — максимум neutral
        for hid in targets:
            add(hid, "neutral", "«Частично» без подтверждения конкретной причины — цель не растёт")
        for hid in matched:
            if hid not in targets:
                add(hid, "support_soft", "Свободный текст подтверждает именно этот механизм")
        read = "«Частично»: основная причина из вопроса не подтверждена"
        if free_text:
            read += f", текст «{free_text[:80]}» указывает на другой механизм"
        read += "."

    if free_text and matched:
        for hid in matched:
            add(hid, "support_soft", "Свободный текст совпал с этим механизмом")
    sweep()
    return {"read": read, "verdicts": verdicts, "next_focus": "уточнить, какой механизм подтвердил текст"}


# ═══════════════════════════════════════════════════════════════════════════
# Итерация 3: мок Агента 4 (Tough_Strategist) — досье, углубление, возражение
# ═══════════════════════════════════════════════════════════════════════════

STRATEGY_MODE_RE = re.compile(r"##\s*РЕЖИМ\s*\n+\s*strategy_architect")
DOSSIER_MODE_RE = re.compile(r"##\s*РЕЖИМ\s*\n+\s*(dossier|deep_dive|challenge)")
DOSSIER_SWARM_RE = re.compile(
    r"##\s*(?:РОЙ: ВЕРХ|РАДАР: ИЕРАРХИЯ ПРАВДЫ) \(JSON\)\s*\n(\{.*?\})\n\s*\n##", re.DOTALL
)
DOSSIER_BLOCK_RE = re.compile(r"##\s*БЛОК ДОСЬЕ \(JSON\)\s*\n(\{.*?\})\n\s*\n##", re.DOTALL)
DOSSIER_OBJECTION_RE = re.compile(r"##\s*ВОЗРАЖЕНИЕ ПОЛЬЗОВАТЕЛЯ \(JSON\)\s*\n(\{.*?\})\n\s*\n##", re.DOTALL)
DIAGNOSIS_JSON_RE = re.compile(r"##\s*ДИАГНОСТИКА \(JSON\)\s*\n(\{.*?\})\n\s*\n##", re.DOTALL)
# в промптах Агента 4 после профиля идут ещё несколько JSON-секций: жадный PROFILE_RE их бы съел
DOSSIER_PROFILE_RE = re.compile(r"##\s*ПРОФИЛЬ ПОЛЬЗОВАТЕЛЯ \(JSON\)\s*\n(\{.*?\})\n\s*\n##", re.DOTALL)
DOSSIER_STRATEGY_RE = re.compile(
    r"##\s*ВЫБРАННЫЙ МАРШРУТ[^\n]*\n.*?\n(\{.*?\})\n\s*\n##", re.DOTALL
)

STUCK_RU: dict[str, str] = {
    "choice_between_options": "выбор между вариантами",
    "execution_stall": "застревание в исполнении",
    "no_clarity": "нехватка ясности",
    "fear_block": "страх блокирует шаг",
    "negotiation_conflict": "конфликт переговоров",
    "resource_exhaustion": "истощение ресурса",
    "avoidance": "избегание",
}

SLICE_RU: dict[str, str] = {
    "root_reframing": "корень / смена рамки",
    "economics_and_resources": "экономика и ресурсы",
    "strategy_and_mechanics": "стратегия и механика",
    "risk_and_constraints": "реальные риски и среда",
    "cognitive_trap": "когнитивная петля",
    "hidden_payoff": "скрытая выгода / перенос",
}

NEW_FACT_MARKERS: tuple[str, ...] = (
    "на самом деле",
    "новый факт",
    "уже",
    "сдвинул",
    "перенес",
    "перенёс",
    "появил",
    "предложил",
    "врач",
    "болезн",
    "переезд",
    "развод",
    "увол",
    "кредит",
    "ребен",
    "ребён",
    "декрет",
    "сумма",
    "дата",
    "месяц",
    "неверно",
    "ошиб",
)


def _pct(weight: Any) -> str:
    return f"{round(float(weight or 0) * 100)}%"


def _first_sentence(text: str, limit: int = 220) -> str:
    cleaned = re.sub(r"\s+", " ", str(text or "")).strip()
    if not cleaned:
        return ""
    cut = re.split(r"(?<=[.!?])\s", cleaned, maxsplit=1)[0]
    return cut[:limit]


def _dossier_inputs(user_prompt: str) -> dict[str, Any]:
    context = _json_block(CONTEXT_JSON_RE, user_prompt, {})
    swarm = _json_block(DOSSIER_SWARM_RE, user_prompt, {})
    profile = _json_block(DOSSIER_PROFILE_RE, user_prompt, {}) or _extract_profile(user_prompt)
    history = _json_block(HISTORY_JSON_RE, user_prompt, [])
    diagnosis = _json_block(DIAGNOSIS_JSON_RE, user_prompt, {})
    strategy = _json_block(DOSSIER_STRATEGY_RE, user_prompt, {})
    return {
        "context": context,
        "swarm": swarm,
        "profile": profile,
        "history": history,
        "diagnosis": diagnosis,
        "strategy": strategy,
    }


def _winner_lines(swarm: dict[str, Any]) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    winners = [w for w in (swarm.get("winners") or []) if isinstance(w, dict)]
    first = winners[0] if winners else None
    second = winners[1] if len(winners) > 1 else None
    return first, second


def _constraint_lines(context: dict[str, Any], limit: int = 3) -> list[str]:
    lines: list[str] = []
    for item in (context.get("confirmed_constraints") or [])[:limit]:
        if not isinstance(item, dict):
            continue
        answers = item.get("answers") or []
        if not answers:
            continue
        lines.append(f"{item.get('parameter', 'параметр')}: {', '.join(str(a) for a in answers)}")
    return lines


def _nuance_lines(profile: dict[str, Any], limit: int = 3) -> list[str]:
    impact_rank = {"low": 1, "medium": 3, "high": 5, "1": 1, "2": 2, "3": 3, "4": 4, "5": 5}
    nuances = [n for n in (profile.get("life_nuances") or []) if isinstance(n, dict)]
    nuances.sort(key=lambda n: impact_rank.get(str(n.get("impact_weight") or "medium"), 3), reverse=True)
    lines: list[str] = []
    for item in nuances[:limit]:
        mark = "" if item.get("is_current", True) else " (срок истёк — не фундамент, а гипотеза)"
        lines.append(f"{item.get('fact', '')} — вес {item.get('impact_weight', 'medium')}{mark}")
    return lines


def _asset_lines(profile: dict[str, Any], limit: int = 3) -> list[str]:
    """Подтверждённые активы: mock обязан опирать рычаг на них, а не на «просто напрягись»."""
    lines: list[str] = []
    for item in (profile.get("assets_and_superpowers") or []):
        if not isinstance(item, dict):
            continue
        asset = str(item.get("asset") or "").strip()
        if not asset:
            continue
        leverage = str(item.get("leverage_potential") or "").strip()
        evidence = str(item.get("evidence") or "").strip()
        detail = leverage or evidence
        lines.append(f"{asset[:120]}" + (f" — {detail[:140]}" if detail else ""))
        if len(lines) >= limit:
            break
    return lines


def _asset_sentence(profile: dict[str, Any]) -> str:
    lines = _asset_lines(profile, limit=2)
    if not lines:
        return (
            "Подтверждённых активов в профиле пока нет: не выдумывай их, а в Фазе 0 создай один "
            "проверяемый актив (навык с доказательством, первый платящий клиент или резерв на месяц)."
        )
    return "Опора — уже подтверждённые активы: " + "; ".join(lines) + "."


def _leverage_roadmap(
    *,
    stop: str,
    phase_zero: str,
    threshold: str,
    phase_one: str,
    first_step: str,
    failure: str,
    cost: str,
) -> str:
    """Четыре секции Блока 05 с измеримым порогом; 48 часов — только горизонт первого шага."""
    return "\n\n".join(
        [
            f"### Стоп-лист — что заморозить прямо сейчас\n{stop}",
            (
                f"### Фаза 0 — Разблокировка фундамента (2–6 недель)\n{phase_zero}\n"
                f"**Порог перехода:** {threshold}"
            ),
            f"### Фаза 1 — Основной стратегический маневр (1–3 месяца)\n{phase_one}",
            (
                f"### Первый открывающий шаг (48 часов – 7 дней)\n{first_step}\n"
                f"**Критерий срыва:** {failure}\n"
                f"**Цена бездействия:** {cost}"
            ),
        ]
    )


PLAN_LINE_RE = re.compile(r"^\d{2}\. `([a-z_]+)`", re.MULTILINE)
KNOWN_BLOCK_IDS = {
    "verdict",
    "reality_vs_strategy",
    "self_deception",
    "hidden_context",
    "failure_modes",
    "leverage_action",
}


def _plan_from_prompt(user_prompt: str) -> list[str]:
    """Читает план блоков из раздела промпта «БЛОКИ ЭТОЙ СЕССИИ»: один источник правды."""
    if "## БЛОКИ ЭТОЙ СЕССИИ" not in user_prompt:
        return []
    chunk = user_prompt.split("## БЛОКИ ЭТОЙ СЕССИИ", 1)[1].split("\n## ", 1)[0]
    return [block_id for block_id in PLAN_LINE_RE.findall(chunk) if block_id in KNOWN_BLOCK_IDS]


MOCK_ROOT_ANOMALY_KINDS = {"unexplained_survival", "abstract_plan", "broken_foundation", "missing_root"}
MOCK_RUNWAY_LOW_RE = re.compile(
    r"(?:подушк|запас|резерв|накоплен)\w*[^.;]{0,30}?\b(?:0|ноль)\s*(?:месяц|мес)\w*"
    r"|(?:подушк|запас|резерв|накоплен)\w*[^.;]{0,30}(?:\bнет\b|отсутству|меньше\s+месяц|<\s*1|до\s+месяц)"
    r"|\b(?:0|ноль)\s*(?:месяц|мес)\w*[^.;]{0,25}(?:подушк|запас|резерв)",
    re.IGNORECASE,
)
MOCK_ROOT_SLICE = "root_reframing"
MOCK_INCOME_ZERO_RE = re.compile(
    r"доход\w*\s*(?:=|—|-|:)?\s*(?:ноль|нулев|0\b)|без\s+дохода|нет\s+дохода|дохода\s+нет|не\s+работаю",
    re.IGNORECASE,
)
MOCK_OBLIGATIONS_RE = re.compile(
    r"аренд|ипотек|кредит|платеж|платёж|иждивен|на\s+мне\s+(?:семья|дети|жена|муж)|жена|дети|ребен|ребён|семья",
    re.IGNORECASE,
)


def _mock_root_anomaly(context: dict[str, Any]) -> dict[str, Any] | None:
    items = [item for item in (context.get("structural_anomalies") or []) if isinstance(item, dict)]
    ranked = sorted(
        (item for item in items if str(item.get("kind")) in MOCK_ROOT_ANOMALY_KINDS),
        key=lambda item: ({"high": 0, "medium": 1, "low": 2}.get(str(item.get("severity")), 3), str(item.get("id"))),
    )
    return ranked[0] if ranked else None


def _mock_root_confirmed(swarm: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        item
        for item in (swarm.get("CONFIRMED_FACTORS") or [])
        if isinstance(item, dict) and str(item.get("slice")) == MOCK_ROOT_SLICE
    ]


def _mock_reframing_required(swarm: dict[str, Any], context: dict[str, Any]) -> bool:
    strength = (swarm.get("SLICE_STRENGTH") or {}).get(MOCK_ROOT_SLICE) or {}
    root_peak = float(strength.get("max_confidence") or 0.0)
    return bool(_mock_root_confirmed(swarm)) or root_peak >= 0.55 or _mock_root_anomaly(context) is not None


def _mock_feasibility(context: dict[str, Any]) -> dict[str, str] | None:
    texts = [
        " ".join(str(a) for a in (item.get("answers") or []))
        for item in (context.get("verified_constraints") or context.get("confirmed_constraints") or [])
        if isinstance(item, dict)
    ]
    facts = " ".join(texts)
    anomaly = _mock_root_anomaly(context)
    income_zero = bool(MOCK_INCOME_ZERO_RE.search(facts)) or (
        anomaly is not None and anomaly.get("id") == "income_zero_with_obligations"
    )
    obligations = bool(MOCK_OBLIGATIONS_RE.search(facts)) or (
        anomaly is not None and anomaly.get("id") == "income_zero_with_obligations"
    )
    runway_low = bool(MOCK_RUNWAY_LOW_RE.search(facts))
    if not ((income_zero and obligations) or runway_low or (income_zero and MOCK_OBLIGATIONS_RE.search(facts))):
        return None
    blocker = anomaly.get("anomaly") if anomaly is not None else (
        next((text for text in texts if MOCK_INCOME_ZERO_RE.search(text)), "Доход нулевой при жилье и иждивенцах")
    )
    return {
        "blocker": str(blocker)[:180].rstrip(" ,;:—."),
        "weeks": "6",
        "return_threshold": "когда появится подтверждённый доход, покрывающий базовые расходы, и запас хотя бы на 1 месяц",
    }


def _mock_topic(context: dict[str, Any]) -> str:
    framing = str(context.get("situation_framing") or "").strip()
    first = re.split(r"(?<=[.!?])\s+", framing)[0] if framing else ""
    return re.sub(r"\s+", " ", first).strip(" .;:—-")[:120] or "исходная задача"


def _mock_dossier_plan(swarm: dict[str, Any], profile: dict[str, Any], context: dict[str, Any] | None = None) -> list[str]:
    """Тот же план блоков, что и на бэкенде: психология только при сигнале среза."""
    attribution = float(swarm.get("attribution_max_confidence") or 0.0)
    hidden = float(swarm.get("hidden_context_max_confidence") or 0.0)
    contradiction_evidence = any(
        int(item.get("evidence_count") or 1) >= 2
        for item in (profile.get("contradictions_and_defenses") or [])
        if isinstance(item, dict)
    )
    plan = ["verdict", "reality_vs_strategy"]
    if attribution >= 0.55 or contradiction_evidence:
        plan.append("self_deception")
    hidden_confirmed = int(swarm.get("hidden_context_confirmed") or 0) > 0
    if hidden >= 0.65 and hidden_confirmed:
        plan.append("hidden_context")
    else:
        plan.append("failure_modes")
    plan.append("leverage_action")
    return plan


def constraint_refs_preview(context: dict[str, Any], limit: int = 2) -> list[str]:
    refs: list[str] = []
    for item in (context.get("confirmed_constraints") or [])[:limit]:
        if not isinstance(item, dict) or not item.get("answers"):
            continue
        refs.append(f"{item.get('parameter')}: {', '.join(str(a) for a in item['answers'])[:48]}")
    return refs


MOCK_PHYSICAL_RISK_RE = re.compile(
    r"безопас|здоров|болезн|инвалид|ребен|ребён|иждивен|уход|присмотр|"
    r"аренд|жиль|ипотек|кредит|долг|платеж|платёж|доход|зарплат|работ|"
    r"суд|право|угроз|шантаж|насили|виз[аы]|гражданств",
    re.IGNORECASE,
)


def _strategy_payload(user_prompt: str) -> dict[str, Any]:
    """Mock Strategy_Architect: три ортогональные ставки на реальных фактах сессии."""
    data = _dossier_inputs(user_prompt)
    context, swarm, profile = data["context"], data["swarm"], data["profile"]
    blocker = _mock_feasibility(context)
    topic = _mock_topic(context)
    constraints = _constraint_lines(context, limit=4)
    nuances = _nuance_lines(profile, limit=2)
    assets = _asset_lines(profile, limit=2)
    asset_phrase = (
        f"Опора — подтверждённый актив: {assets[0]}."
        if assets
        else "Подтверждённых активов нет: в Фазе 0 создаётся один проверяемый актив, а не новая идентичность."
    )
    anomaly = _mock_root_anomaly(context)
    confirmed = [item for item in (swarm.get("CONFIRMED_FACTORS") or []) if isinstance(item, dict)]
    first = confirmed[0] if confirmed else next(
        (item for item in (swarm.get("winners") or []) if isinstance(item, dict)), None
    )
    root_line = ""
    if anomaly is not None:
        root_line = str(anomaly.get("anomaly") or "").strip()
    elif first is not None:
        root_line = str(first.get("title") or "").strip()
    hard = list(constraints)
    # аномалия попадает в «жёсткие» только если она про физику/безопасность/право,
    # а не про психологический механизм вроде «симптом выбран вместо причины»
    if (
        blocker is None
        and anomaly is not None
        and anomaly.get("id") == "income_zero_with_obligations"
        and root_line
        and root_line not in hard
    ):
        hard.insert(0, root_line)
    hard.extend(line for line in nuances if MOCK_PHYSICAL_RISK_RE.search(line))
    if blocker is not None:
        hard.insert(0, f"Блокер 0: {blocker['blocker']}")
    if not hard:
        hard = ["Жёсткие ограничения явно не названы: неизвестность нельзя записывать в безопасные."]
    cleaned_hard: list[str] = []
    seen_hard: list[str] = []
    for item in hard:
        line = re.sub(r"\s+", " ", str(item)).strip()[:220]
        if not line:
            continue
        normalized = re.sub(r"\W+", "", line.lower())
        if len(normalized) >= 24 and any(
            normalized in previous or previous in normalized for previous in seen_hard
        ):
            continue
        seen_hard.append(normalized)
        cleaned_hard.append(line)
        if len(cleaned_hard) == 6:
            break
    hard = cleaned_hard

    blocker_text = blocker["blocker"] if blocker is not None else ""
    if blocker_text:
        route_a_title = f"Сначала инфраструктура: снять Блокер 0 — {blocker_text[:110]}"
        route_a_core = (
            f"Маршрут А меняет условие допуска, а не мотивацию: сначала устраняется физический блокер "
            f"«{blocker_text[:150]}», и только после этого основной вопрос «{topic}» возвращается в работу. "
            "Пока базовый ресурс пробит, любые тактические шаги по основному вопросу неисполнимы. "
            f"Фаза 0 (2–6 недель) целиком уходит на блокер. {asset_phrase} Фаза 1 (1–3 месяца) — "
            "возврат к основному вопросу только после измеримого порога."
        )
        route_a_first = (
            f"Подтверждённый доход, покрывающий базовые расходы, и запас минимум на 1 месяц; "
            f"проверка — {blocker['weeks']} недель и письменный порог возврата."
        )
        route_a_verdict = "requires_blocker_zero"
    else:
        route_a_title = "Сначала инфраструктура: убрать условие, которое делает шаг неисполнимым"
        route_a_core = (
            f"Маршрут А меняет инфраструктуру вокруг задачи «{topic}»: сначала создаётся условие, "
            "без которого действие остаётся бумажным — время, деньги, место, человек или правовой статус. "
            "Это не мотивация, а несущая конструкция. Фаза 0 (2–6 недель) собирает это условие, "
            f"Фаза 1 (1–3 месяца) возвращает основной вопрос. {asset_phrase}"
        )
        route_a_first = "Назвать конкретное условие допуска, его измеримый порог и дату проверки в календаре."
        route_a_verdict = "viable_now"

    rationale = f" Подтверждённая опора: {root_line[:150]}." if root_line else ""
    obligations = bool(
        re.search(r"ребен|ребён|иждивен|аренд|ипотек|кредит|долг", " ".join([*constraints, *nuances]), re.IGNORECASE)
    )
    route_b_title = "Локальная оптимизация: купить ресурс малыми обратимыми шагами"
    route_b_core = (
        f"Маршрут Б не ломает текущую конфигурацию: внутри существующих ограничений выделяется один "
        f"обратимый шаг по теме «{topic}», который снижает цену ошибки и даёт проверяемый результат "
        "за короткий срок. Фаза 0 (2–6 недель) подключает уже работающий актив к задаче, Фаза 1 "
        "(1–3 месяца) масштабирует то, что дало измеримый результат. "
        f"{asset_phrase} Он покупает не прорыв, а пространство для следующего решения."
    )
    route_b_buys = "Сохраняет доход, жильё и обязательства, добавляя проверяемый факт вместо надежды."
    route_b_risks = (
        "Цена — время и риск застрять в локальном улучшении: шаг может улучшить симптом, но не снять "
        "Блокер 0. Если через 2–3 недели нет измеримого результата, маршрут надо свернуть, а не тянуть."
    )
    route_b_first = "Один обратимый шаг с числом, сроком и критерием провала; результат фиксируется письменно."

    route_c_title = "Форсированный сдвиг: сменить режим, а не оптимизировать текущий"
    route_c_core = (
        f"Маршрут В форсирует смену конфигурации вокруг «{topic}»: обязательства сокращаются, "
        "роль или место меняются, решение объявляется публично и получает дату. Фаза 0 (2–6 недель) "
        f"закрывает хвост: подушка, страховка, обязательства. {asset_phrase} Фаза 1 (1–3 месяца) — "
        "публичный сдвиг только после этого. Средний сценарий может быть выигрышным, но хвост здесь "
        "несимметричен." + rationale
    )
    route_c_costs = (
        "Честная цена: необратимость, потеря текущей опоры и права на ошибку. "
        + (
            "При жилье, долгах или зависимости других людей один плохой исход бьёт по базовой "
            "безопасности сильнее, чем средний выигрыш."
            if obligations
            else "Пока нет подтверждённого запаса и обязательств, цена ошибки не измерена — это не ноль."
        )
        + " Поэтому вердикт high_tail_risk, а не «просто рискни»."
    )
    route_c_first = (
        "Письменный расчёт худшего исхода: что теряется при провале, кто ещё платит за это и какой "
        "независимый факт подтвердит, что хвост закрыт."
    )

    routes = [
        {
            "id": "R1",
            "title": route_a_title,
            "core_mechanism": route_a_core,
            "what_it_buys": "Снимает физическое условие, без которого остальные ходы не исполняются.",
            "honest_cost_and_risks": (
                "Цена — отсрочка основного вопроса и работа на инфраструктуру. "
                "Если блокер не снят, маршрут не считается выполненным."
                if blocker_text
                else "Цена — время на создание условия и риск перепутать подготовку с действием."
            ),
            "feasibility_verdict": route_a_verdict,
            "first_condition": route_a_first,
        },
        {
            "id": "R2",
            "title": route_b_title,
            "core_mechanism": route_b_core,
            "what_it_buys": route_b_buys,
            "honest_cost_and_risks": route_b_risks,
            "feasibility_verdict": "viable_now",
            "first_condition": route_b_first,
        },
        {
            "id": "R3",
            "title": route_c_title,
            "core_mechanism": route_c_core,
            "what_it_buys": "Быстро меняет конфигурацию и не даёт конфликту законсервироваться.",
            "honest_cost_and_risks": route_c_costs,
            "feasibility_verdict": "high_tail_risk",
            "first_condition": route_c_first,
        },
    ]
    return {"hard_constraints_summary": hard, "routes": routes}


def _dossier_payload(user_prompt: str) -> dict[str, Any]:
    data = _dossier_inputs(user_prompt)
    context, swarm, profile = data["context"], data["swarm"], data["profile"]
    history, diagnosis = data["history"], data["diagnosis"]
    first, second = _winner_lines(swarm)
    domain = str(context.get("domain") or "ситуация")
    constraints = _constraint_lines(context)
    nuances = _nuance_lines(profile)
    contradictions = [c for c in (profile.get("contradictions_and_defenses") or []) if isinstance(c, dict)]
    blind_spots = [b for b in (profile.get("blind_spots") or []) if isinstance(b, dict)]
    flags = [f for f in (context.get("linguistic_flags") or []) if isinstance(f, dict)]
    hidden_share = float(swarm.get("hidden_context_max_confidence") or swarm.get("hidden_context_weight_share") or 0.0)
    # план блоков приходит в промпте от бэкенда; свой расчёт — только запасной путь
    plan = _plan_from_prompt(user_prompt) or _mock_dossier_plan(swarm, profile, context)
    root_anomaly = _mock_root_anomaly(context)
    reframing_required = _mock_reframing_required(swarm, context)
    blocker = _mock_feasibility(context)
    topic = _mock_topic(context)
    probes_used = int(diagnosis.get("probes_used") or len(history) or 0)
    not_provided = [item for item in (context.get("not_provided") or []) if isinstance(item, dict)]

    strategy = data.get("strategy") or {}
    selected_route = strategy.get("selected_route") if isinstance(strategy.get("selected_route"), dict) else {}
    if not selected_route and strategy.get("selected_route_id"):
        # обратная совместимость с плоским payload этапа 05
        selected_route = strategy
    selected_route_id = str(selected_route.get("id") or strategy.get("selected_route_id") or "").strip()
    route_lead = ""
    route_stress = ""
    route_verdict = ""
    route_failure = ""
    route_leverage = ""
    if selected_route_id:
        route_title = str(selected_route.get("title") or "выбранный маршрут").strip()
        route_mechanism = str(selected_route.get("core_mechanism") or "").strip()
        route_condition = str(selected_route.get("first_condition") or "").strip()
        route_cost = str(selected_route.get("honest_cost_and_risks") or "").strip()
        route_verdict_code = str(selected_route.get("feasibility_verdict") or "").strip()
        route_note = str(strategy.get("user_route_note") or "").strip()
        hard_lines = [str(item).strip() for item in (strategy.get("hard_constraints_summary") or []) if str(item).strip()]
        route_lead = "\n\n".join(
            [
                (
                    f"**Досье построено под маршрут {selected_route_id} — «{route_title[:160]}».** "
                    f"Это выбор человека, а не рекомендация сверху."
                ),
                f"**Механизм выбранной ставки.** {route_mechanism[:500]}",
                f"**Условие старта.** {route_condition[:300]}",
                f"**Честная цена, которую нельзя спрятать.** {route_cost[:400]}",
                *([f"**Твоё уточнение к маршруту.** {route_note[:300]}"] if route_note else []),
            ]
        )
        route_verdict = (
            f"**Почему выбран маршрут {selected_route_id} — «{route_title[:180]}».** Он атакует не симптом, "
            f"а узел, который держит тупик: {route_mechanism[:360]} Это не альтернатива отвергнутому пути, "
            "а его выбранная замена."
        )
        constraints_note = "; ".join([*hard_lines[:3], *nuances[:2]]) or "подтверждённые ограничения профиля"
        route_stress = (
            f"**Стресс-тест маршрута {selected_route_id} о реальности.** Проверка идёт о {constraints_note}. "
            f"Что проходит: {route_mechanism[:240]}. Где маршрут упирается: {route_cost[:300]}"
            + (
                " Без снятия Блокера 0 основной шаг остаётся неисполнимым."
                if route_verdict_code == "requires_blocker_zero"
                else ""
            )
            + (
                " Хвостовой риск здесь асимметричен: цена ошибки выше цены паузы, поэтому запуск идёт "
                "только малыми обратимыми шагами с явным стоп-условием."
                if route_verdict_code == "high_tail_risk"
                else ""
            )
        )
        route_failure = "\n".join(
            [
                f"**Где выбранный маршрут {selected_route_id} сломается в ближайшие 2–4 недели — три точки.**",
                (
                    f"- **Старт не наступит.** Условие «{route_condition[:180]}» утонет в подготовке. "
                    "Страховка: назначь дату первого действия в календаре и покажи её человеку, который спросит."
                ),
                (
                    f"- **Цена ударит раньше результата.** {route_cost[:220]} Страховка: заранее определи "
                    "предел расходов и точку остановки, после которой маршрут пересматривается."
                ),
                (
                    "**Уточнение не будет исполнено.** "
                    + (
                        f"Ты просил: «{route_note[:220]}». Страховка: впиши это в первый шаг дословно."
                        if route_note
                        else "Без личного уточнения шаг легко подменить привычной отсрочкой. "
                        "Страховка: сформулируй одно условие запуска своими словами до конца недели."
                    )
                ),
            ]
        )
        if route_verdict_code == "requires_blocker_zero":
            stop = (
                f"Маршрут {selected_route_id} не запускается, пока не снят Блокер 0. Основной вопрос "
                f"«{topic}» заморожен на {strategy.get('blocker_weeks') or '2–6'} недель: без условия "
                f"«{route_condition[:180]}» первый шаг физически неисполним."
            )
            phase_zero = (
                f"Работай только с условием допуска: «{route_condition[:240]}». {_asset_sentence(profile)} "
                "Один разговор о доходе с конкретной суммой и датой, одна заявка или оффер."
            )
            threshold = (
                f"маршрут {selected_route_id} открывается, когда выполнено условие "
                f"«{route_condition[:200]}» и это подтверждено фактом (дата, сумма, подписанное согласие)."
            )
            phase_one = (
                f"После порога запускается механизм маршрута: {route_mechanism[:320]} "
                f"Честная цена, которую принимаешь: {route_cost[:220]}"
            )
            first_step = (
                f"До конца недели сделай один шаг к условию допуска — не к основному вопросу: "
                f"«{route_condition[:200]}». Зафиксируй дату, сумму и дословный ответ."
            )
            failure = (
                "условие допуска не сдвинулось: нет ни одного ответа с датой и суммой, либо вместо "
                "разговора снова началась подготовка."
            )
        else:
            stop = (
                "Ничего замораживать не требуется: запрос уже стоит на первом этаже, базовый ресурс не "
                "пробит. Стоп-лист нужен только для действий, которые конкурируют за те же часы: "
                "отложи одну необязательную инициативу, чтобы освободить время под Фазу 0."
            )
            phase_zero = (
                f"Подготовь запуск маршрута {selected_route_id}: «{route_condition[:220]}». "
                f"{_asset_sentence(profile)} Один измеримый результат, а не план на бумаге."
            )
            threshold = (
                f"маршрут {selected_route_id} открывается, когда условие «{route_condition[:200]}» "
                "подтверждено фактом: датой, суммой или ответом конкретного человека."
            )
            phase_one = (
                f"Запускается основной механизм: {route_mechanism[:320]} "
                f"Честная цена, которую принимаешь: {route_cost[:220]}"
            )
            first_step = (
                f"В течение 48 часов–7 дней соверши одно действие, которое делает условие "
                f"«{route_condition[:200]}» проверяемым: назначь встречу, отправь оффер или назови дату. "
                "Запиши, кому именно и когда."
            )
            failure = (
                "первый шаг не совершён: нет даты, имени адресата и дословного ответа; вместо действия "
                "снова запустилась подготовка."
            )
        phase_one = f"Маршрут {selected_route_id} — «{route_title[:160]}». " + phase_one
        if route_note:
            phase_one += f" Твоё уточнение к маршруту встроено в запуск: «{route_note[:220]}»."
        route_leverage = _leverage_roadmap(
            stop=stop,
            phase_zero=phase_zero,
            threshold=threshold,
            phase_one=phase_one,
            first_step=first_step,
            failure=failure + (" Нарушено твоё уточнение к маршруту." if route_note else ""),
            cost=(
                "через 3–6 месяцев тот же узел останется, а цена входа вырастет: ограничения станут "
                "жёстче, обязательства — больше, выбор — дороже."
            ),
        )


    confirmed_swarm = [item for item in (swarm.get("CONFIRMED_FACTORS") or []) if isinstance(item, dict)]
    confirmed_first = confirmed_swarm[0] if confirmed_swarm else None
    refs_verdict = [f"Фактор: {str(first.get('title', ''))[:70]}"] if first else ["Итог радара: без лидера"]
    if second:
        refs_verdict.append(f"Версия: {str(second.get('title', ''))[:70]}")

    # ── 01 verdict: только корневой структурный диагноз, без фактов реальности и советов ──
    if confirmed_first:
        top_line = (
            f"**Твой корень — не дефицит информации, а подтверждённый фактор «{confirmed_first.get('title', '')}» "
            f"(уверенность {_pct(confirmed_first.get('confidence') or confirmed_first.get('weight'))}, "
            f"срез «{SLICE_RU.get(str(confirmed_first.get('slice')), 'срез')}»).** "
            f"{_first_sentence(confirmed_first.get('description', ''))}"
        )
    elif first:
        top_line = (
            f"**Твой корень — механизм «{first.get('title', '')}» "
            f"(уверенность {_pct(first.get('weight'))}, срез «{SLICE_RU.get(str(first.get('slice')), 'срез')}»): "
            "радар не дал подтверждённого фактора, поэтому это верхняя версия, а не приговор.** "
            f"{_first_sentence(first.get('description', ''))}"
        )
    else:
        top_line = (
            "**Твой корень — непроверенное допущение, а не внешнее обстоятельство.** Рой не дал лидера: "
            "ситуация держится на двух равных объяснениях, и зонды не смогли их развести."
        )
    second_line = (
        f"Рядом держится «{second.get('title', '')}» ({_pct(second.get('weight'))} уверенности) — не соперник, "
        "а подпорка: без неё верхняя версия не была бы такой устойчивой."
        if second
        else "Второго сопоставимого механизма нет: верх оторвался от хвоста, поэтому лечить нужно одно звено, а не пять."
    )
    structural_line = (
        f"Тупик структурный: ограничение превращается в защиту, защита — в поведение, а поведение "
        f"подтверждает ограничение. Домен «{domain}», тип тупика — "
        f"{STUCK_RU.get(str(context.get('stuck_type')), 'не определён')}, "
        f"зондов пройдено: {probes_used}."
    )
    verdict_parts: list[str] = []
    if reframing_required:
        if root_anomaly is not None:
            target = str(root_anomaly.get("anomaly") or "").rstrip(". ")
            why = str(root_anomaly.get("why_it_matters") or "").rstrip(". ")
        else:
            root_led = (_mock_root_confirmed(swarm) or [first or {}])[0]
            target = f"«{root_led.get('title', '')}»"
            why = _first_sentence(str(root_led.get("description") or ""))
        verdict_parts.append(
            f"**Ты пришёл решать задачу «{topic}», но это ложный фасад.** Реальная авария находится "
            f"на уровень выше: {target}. {why}. Пока этот узел не решён, разговор про исходный вопрос бессмыслен."
        )
    verdict_content = "\n\n".join([*verdict_parts, top_line, second_line, structural_line])
    if route_verdict:
        verdict_content = f"{route_verdict}\n\n{verdict_content}"

    # ── 02 reality_vs_strategy: только математика ресурсов и ограничения, без психологии ──
    reality_lines = constraints or nuances or [
        "Числа не названы: это неизвестность, а не ноль. Пока нет суммы, срока и обязательств, любой план — допущение."
    ]
    missing_line = (
        "Сколько именно нужно денег и на какой срок — не названо: без этого числа решение не проверяемо, "
        "его нельзя ни подтвердить, ни опровергнуть."
        if not constraints and not nuances
        else "Точка разрыва: план требует запаса, которого нет ни в календаре, ни в деньгах, а решение "
        "отложено до момента, когда запас появится сам. Сам запас не появится."
    )
    reality_parts: list[str] = []
    if blocker is not None:
        reality_parts.append(
            f"**Расчёт не создаёт денег.** {blocker['blocker']} — при таком ресурсе любой подсчёт дефицита "
            "даст нехватку; бумажная математика не снимает физический блокер."
        )
    reality_content = "\n\n".join(
        [
            *reality_parts,
            "**Ресурсная математика: план требует запаса, которого в твоих числах нет.**",
            "\n".join(f"- {line}" for line in reality_lines[:3]),
            missing_line,
            "Не трогай то, что уже держит: источник дохода и зафиксированные обязательства работают, "
            "их надо учитывать, а не оптимизировать.",
        ]
    )

    if route_stress:
        reality_content = f"{route_stress}\n\n{reality_content}"

    # ── 03 self_deception: только петля и одна цитата, без финансовой части ──
    if contradictions:
        contradiction = contradictions[0]
        declared = str(contradiction.get("declared", "")).strip("«»\"' ")
        observed = str(contradiction.get("observed_pattern", "")).strip("«»\"' ")
        self_deception_head = (
            f"Расхождение `{contradiction.get('id', 'C1')}`: ты декларируешь «{declared}», "
            f"а в поведении видно «{observed}». Механизм защиты — "
            f"{contradiction.get('defense_mechanism', 'рационализация')}."
        )
        refs_self = [f"Противоречие: {declared[:64]}"]
    else:
        self_deception_head = (
            "Явного расхождения профиль не дал: защита держится на самой формулировке запроса, "
            "где причина вынесена наружу, а авторство спрятано."
        )
        refs_self = [f"Фактор: {str(first.get('title', ''))[:70]}"] if first else ["Зонд 1: первый раскол"]

    single_quote = ""
    for step in history:
        if not isinstance(step, dict):
            continue
        chosen = step.get("chosen_labels") or []
        free = str(step.get("free_text") or "").strip()
        if free:
            single_quote = f"Твои слова в зонде {step.get('step')}: «{free[:120]}»."
            break
        if chosen:
            single_quote = f"В зонде {step.get('step')} ты выбрал «{chosen[0]}» — и это выбор в пользу отсрочки."
            break
    if not single_quote and flags:
        flag = flags[0]
        single_quote = f"В твоей речи «{flag.get('quote', '')}» — {flag.get('read', flag.get('label', ''))}."
    loop = (
        "Петля: тревога → требование гарантий → отложенное действие → «сейчас рано» → усиление тревоги. "
        "Каждый круг делает следующий шаг дороже, а вина за паузу перекладывается на обстоятельства."
    )
    self_deception_content = "\n\n".join(
        [self_deception_head] + ([single_quote] if single_quote else []) + [loop]
    )

    # ── 04 hidden_context / failure_modes: психология только при подтверждённом срезе ──
    hidden_confirmed = "hidden_context" in plan
    failure_content = ""
    if hidden_confirmed:
        blind = blind_spots[0] if blind_spots else None
        blind_note = str(blind.get("hypothesis") or blind.get("note") or "") if blind else ""
        hidden_content = "\n\n".join(
            [
                f"Срез «скрытый контекст и выгода» держит уверенность {_pct(hidden_share)} — это уже не шум.",
                (
                    f"Слепая зона {blind.get('id', 'B1')} ({blind.get('domain', 'сфера')}): {blind_note}. "
                    "Именно она объясняет, почему пауза сохраняется, хотя ты её видишь."
                    if blind
                    else "Прямой слепой зоны в профиле нет: выгода сидит в самом ритуале откладывания — он снимает тревогу сегодня."
                ),
                (
                    "Проблема защищает тебя от одного конкретного разговора, который придётся провести, "
                    "если решение состоится. Пока решения нет, разговора нет — это и удерживает конструкцию."
                ),
            ]
        )
        hidden_leader = next(
            (w for w in (swarm.get("winners") or []) if isinstance(w, dict) and w.get("slice") == "hidden_payoff"),
            None,
        )
        refs_hidden = (
            [f"Слепая зона: {blind_note[:64]}"]
            if blind
            else ([f"Фактор: {str(hidden_leader.get('title', ''))[:70]}"] if hidden_leader else refs_verdict)
        )
    else:
        # срез не подтвердился: вместо пустой заглушки — где сломается план и чем подстраховать
        weak_spots = [str(item.get("parameter")) for item in not_provided[:2] if isinstance(item, dict)]
        weak_spots += [str(item.get("answers")[0])[:60] for item in (context.get("confirmed_constraints") or [])[:1]
                       if isinstance(item, dict) and item.get("answers")]
        guard = (
            f"Не хватает данных по параметрам: {', '.join(weak_spots)} — без них ход 1 может упереться в неизвестное."
            if weak_spots
            else "Сырых цифр мало: первый же ответ рынка может обнулить расчёт, поэтому фиксируй результат сразу."
        )
        failure_content = "\n\n".join(
            [
                "**Где план сломается — три узких места и подстраховка.**",
                "\n".join(
                    [
                        "- **Срок сорвётся.** Дедлайн держится на слове: поставь его в календарь с напоминанием "
                        "за 24 часа до конца теста и назови дату вслух тому, кто спросит.",
                        "- **Ответ будет размытым.** «Позже» и «надо подумать» — это не результат. Фиксируй дословно "
                        "фразу и время ответа; размытый ответ считается провалом теста.",
                        f"- **Данных не хватит для расчёта.** {guard}",
                    ]
                ),
            ]
        )
        unknown_refs = [f"Неизвестно: {str(item.get('parameter'))[:48]}" for item in not_provided[:2]]
        refs_hidden = constraint_refs_preview(context) or unknown_refs or refs_verdict

    if route_failure:
        failure_content = route_failure

    # ── 05 leverage_action: только ходы и проверка, без пересказа диагноза ──
    deadline = ""
    for item in context.get("confirmed_constraints") or []:
        if isinstance(item, dict) and "deadline" in str(item.get("parameter_id", "")) and item.get("answers"):
            deadline = str(item["answers"][0])
            break
    horizon = deadline or "ближайшие 6 недель"
    resolved_facts = [
        str(item.get("resolved_fact") or "").strip()
        for item in (context.get("resolved_anomalies") or [])
        if isinstance(item, dict) and str(item.get("resolved_fact") or "").strip()
    ]
    frame_blocker = blocker is not None and "рамк" in str(blocker.get("blocker") or "").lower()
    if blocker is not None and frame_blocker:
        known = (
            f" Уже вскрыто в парадоксах: {resolved_facts[0][:140]}. Повторно спрашивать это запрещено."
            if resolved_facts
            else ""
        )
        leverage_content = _leverage_roadmap(
            stop=(
                f"Основной вопрос «{topic}» заморожен на {blocker['weeks']} недель как физически "
                f"неисполнимый, пока не снят блокер: {blocker['blocker']}.{known} Ходы по основному "
                "вопросу в этот горизонт запрещены."
            ),
            phase_zero=(
                "Проверь рамку на одном разговоре с человеком, который видит ситуацию со стороны: что, "
                "по его наблюдению, держит паузу — следствие или причина. Запиши дословный ответ и один "
                f"факт, который он назовёт. {_asset_sentence(profile)}"
            ),
            threshold=(
                f"основной вопрос возвращается, {blocker['return_threshold']}; до этого разговор о нём "
                "не перезапускается."
            ),
            phase_one=(
                f"После порога возвращаешься к вопросу «{topic}» и запускаешь основной маневр только "
                "теперь — с проверенной причиной, а не с симптомом."
            ),
            first_step=(
                "В течение 48 часов–7 дней проведи этот один разговор. Запиши, кто говорил, что ответил "
                f"дословно и какой факт назван. Дедлайн: {horizon}."
            ),
            failure=(
                "ответ снова описывает следствие («не могу начать», «не получается»), разговор не "
                "состоялся или прозвучало «позже»."
            ),
            cost=(
                "через 3–6 месяцев та же пауза сохранится, но цена выхода вырастет: разговор придётся "
                "вести с более слабой позиции и с большим числом обязательств."
            ),
        )
    elif blocker is not None and resolved_facts:
        leverage_content = _leverage_roadmap(
            stop=(
                f"Основной вопрос «{topic}» заморожен на {blocker['weeks']} недель, пока не снят блокер: "
                f"{blocker['blocker']}. Уже вскрыто в парадоксах: {resolved_facts[0][:140]} — это факт, "
                "а не неизвестность. Одна необязательная трата тоже замораживается до Фазы 1."
            ),
            phase_zero=(
                "Проверь цену названной опоры: один разговор об условиях поддержки — что даётся, до какой "
                "даты и что придётся вернуть. Закрой одну расходную опцию письменно с датой. "
                f"{_asset_sentence(profile)}"
            ),
            threshold=(
                f"основной вопрос возвращается, {blocker['return_threshold']}; условия поддержки названы "
                "дословно, а расходная опция закрыта."
            ),
            phase_one=(
                f"После порога запускается основной маневр по вопросу «{topic}»: опора уже проверена, "
                "цена названа, обязательства не растут вслепую."
            ),
            first_step=(
                "В течение 48 часов–7 дней проведи один разговор об условиях и закрой одну трату; "
                f"зафиксируй дату, сумму и дословный ответ. Дедлайн: {horizon}."
            ),
            failure=(
                "условия поддержки не названы, нет даты ответа или расходная опция осталась открытой."
            ),
            cost=(
                "через 3–6 месяцев зависимость от названной опоры станет дороже: условия пересмотрят без "
                "тебя, а разговор придётся вести из более слабой позиции."
            ),
        )
    elif blocker is not None:
        leverage_content = _leverage_roadmap(
            stop=(
                f"Основной вопрос «{topic}» заморожен на {blocker['weeks']} недель как физически "
                f"неисполнимый, пока не снят блокер: {blocker['blocker']}. Ходы по основному вопросу и "
                "необязательные траты в этот горизонт запрещены."
            ),
            phase_zero=(
                "Закрой дыру в базовом ресурсе: один разговор о доходе с конкретной суммой и датой, "
                "одна заявка или оффер, один письменный отказ от расходной опции. "
                f"{_asset_sentence(profile)}"
            ),
            threshold=(
                f"основной вопрос возвращается, {blocker['return_threshold']}; подтверждение — дата, "
                "сумма или подписанное согласие, а не обещание."
            ),
            phase_one=(
                f"После порога запускается основной маневр по вопросу «{topic}»: ресурс уже закрыт, "
                "поэтому первый шаг не сжигает последний запас."
            ),
            first_step=(
                "В течение 48 часов–7 дней сделай два измеримых действия из Фазы 0; фиксируй время, "
                f"сумму и дословный ответ. Дедлайн: {horizon}."
            ),
            failure=(
                "ни один разговор не состоялся, нет ни одной даты ответа или расходная опция осталась "
                "открытой."
            ),
            cost=(
                "через 3–6 месяцев нулевой доход при тех же обязательствах съест остатки запаса, и "
                "разговор придётся вести уже из долговой ямы."
            ),
        )
    else:
        leverage_lines = _asset_lines(profile, limit=1)
        asset_hint = (
            f" Опора — уже подтверждённый актив: {leverage_lines[0]}."
            if leverage_lines
            else " Подтверждённых активов нет: создай один проверяемый актив, а не начинай с нуля."
        )
        leverage_content = _leverage_roadmap(
            stop=(
                "Замораживать сам запрос не требуется: базовый ресурс не пробит. Заморозь одну "
                "необязательную инициативу, которая конкурирует за те же часы, чтобы освободить время "
                "под Фазу 0."
            ),
            phase_zero=(
                "Закрой одну опцию письменно и назначь плату за откладывание: выбери резервный вариант "
                "или право передумать, поставь дату в календаре. После этой даты пути назад нет."
                f"{asset_hint}"
            ),
            threshold=(
                "опция закрыта письменно, дата в календаре есть, и один измеримый результат Фазы 0 "
                "подтверждён (время, сумма или ответ конкретного человека)."
            ),
            phase_one=(
                "После порога запускается основной маневр: тот же разговор или запуск, но уже без "
                "резервной лазейки, которая держала ситуацию открытой."
            ),
            first_step=(
                f"В течение 48 часов–7 дней соверши одно действие, которое откладывается, и запиши два "
                f"числа: сколько времени оно заняло и что реально ответили. Дедлайн: {horizon}."
            ),
            failure=(
                "действие не состоялось или вместо ответа прозвучало «позже»; это фиксируется как "
                "провал, а не как отсрочка."
            ),
            cost=(
                "через 3–6 месяцев вход подорожает: тот же разговор придётся вести с более слабой "
                "позиции и с большим числом обязательств."
            ),
        )

    constraint_refs = [
        f"{item.get('parameter')}: {', '.join(str(a) for a in (item.get('answers') or []))[:48]}"
        for item in (context.get("confirmed_constraints") or [])[:2]
        if isinstance(item, dict) and item.get("answers")
    ]
    refs_reality = constraint_refs or ["Обстоятельства: профиль без подтверждённых цифр"]
    first_nuance = (profile.get("life_nuances") or [None])[0]
    if isinstance(first_nuance, dict) and first_nuance.get("fact"):
        nuance_ref = f"Обстоятельство: {str(first_nuance['fact'])[:60]}"
        refs_reality = refs_reality[:1] + [nuance_ref]
    if history:
        step = history[0] if isinstance(history[0], dict) else {}
        detail = str(step.get("free_text") or ", ".join(step.get("chosen_labels") or []) or step.get("read") or "")
        refs_self.append(f"Зонд {step.get('step', 1)}: {detail[:52]}")
    unknown_leverage = [f"Неизвестно: {str(item.get('parameter'))[:48]}" for item in not_provided[:1]]
    refs_leverage = constraint_refs[:1] or unknown_leverage or refs_verdict

    if route_lead:
        if route_leverage:
            leverage_content = route_leverage
        else:
            leverage_content = f"{route_lead}\n\n{leverage_content}"
        refs_leverage = [f"Маршрут {selected_route_id}: {route_title[:60]}"] + refs_leverage

    note = (
        f"Досье собрано по зондам ({probes_used}): верх роя — {_pct(first.get('weight')) if first else 'без лидера'}, "
        f"срез скрытой выгоды — {_pct(hidden_share)}."
    )
    if not_provided:
        note += f" Пропусков калибровки: {len(not_provided)} — это неизвестность, не ноль."

    by_id: dict[str, dict[str, Any]] = {
        "verdict": {
            "title": _clip_text(
                (
                    f"Вердикт: держит «{confirmed_first.get('title')}»"
                    if confirmed_first
                    else (
                        f"Вердикт: верхняя версия «{first.get('title')}»"
                        if first
                        else "Вердикт: радар не дал лидера"
                    )
                ),
                120,
            ),
            "content": verdict_content,
            "evidence_refs": refs_verdict,
        },
        "reality_vs_strategy": {
            "title": "Реальность против стратегии",
            "content": reality_content,
            "evidence_refs": refs_reality,
        },
        "self_deception": {
            "title": "Анатомия ловушки",
            "content": self_deception_content,
            "evidence_refs": refs_self,
        },
        "hidden_context": {
            "title": "Скрытый контекст и вторичная выгода",
            "content": hidden_content if hidden_confirmed else "",
            "evidence_refs": refs_hidden,
        },
        "failure_modes": {
            "title": "Где план сломается",
            "content": failure_content,
            "evidence_refs": refs_hidden,
        },
        "leverage_action": {
            "title": (
                f"Рычаг под маршрут {selected_route_id}: Стоп-лист, Фаза 0 и первый шаг"
                if selected_route_id
                else "Рычаг: Стоп-лист, Фаза 0 и первый шаг"
            ),
            "content": leverage_content,
            "evidence_refs": refs_leverage,
        },
    }
    blocks = [{"id": block_id, **by_id[block_id]} for block_id in plan if by_id.get(block_id, {}).get("content")]
    return {"strategist_note": note, "blocks": blocks}


def _deep_dive_payload(user_prompt: str) -> dict[str, Any]:
    data = _dossier_inputs(user_prompt)
    block = _json_block(DOSSIER_BLOCK_RE, user_prompt, {})
    history = data["history"]
    first, _ = _winner_lines(data["swarm"])
    block_id = str(block.get("id") or "verdict")
    quote = ""
    for step in history:
        if isinstance(step, dict) and step.get("chosen_labels"):
            quote = f"выбор «{step['chosen_labels'][0]}» в зонде {step.get('step')}"
            break
    mechanism = first.get("title", "ведущий механизм") if first else "ведущий механизм"
    reply = "\n\n".join(
        [
            f"**Углубление блока `{block_id}`: механика, а не пересказ.**",
            (
                f"1. Исходное ограничение превращается в запрет на действие: пока нет гарантии, шаг не делается.\n"
                f"2. Запрет требует оправдания — им становится «{mechanism}».\n"
                f"3. Оправдание подкрепляется разовым фактом ({quote or 'любой свежий повод'}) и становится правилом.\n"
                f"4. Правило снижает цену бездействия: сегодня ничего не решается, значит и ошибки нет.\n"
                f"5. К следующему кругу вход дороже: тот же разговор идёт уже с более слабой позиции."
            ),
            "**Сценарий провала (3–6 месяцев).**",
            (
                "К третьему месяцу повод, из-за которого всё отложено, перестаёт быть новостью, но решение "
                "не принимается: вместо него появляется новая подготовка. К пятому — обязательства вырастают, "
                "а тот же выбор требует уже в полтора раза больше денег и времени. В этот момент ты "
                "скажешь себе: «поздно, поезд ушёл» — и это будет следствием, а не причиной."
            ),
            "**Сценарий выхода.**",
            (
                "Цепочка рвётся не в конце, а во втором звене: оправдание лишается опоры, если первый шаг "
                "делается до того, как появится гарантия. Первый день после разрыва выглядит скучно: один "
                "разговор, два числа на бумаге, никакого облегчения — только снятая неопределённость."
            ),
            (
                f"**Проверочный вопрос:** какое конкретное число (сумма, срок, чей-то ответ) должно появиться "
                f"в твоих записях до конца этой недели, чтобы блок `{block_id}` считался проверенным, а не красивым?"
            ),
        ]
    )
    return {"strategist_reply": reply, "updated_content": None}


def _has_new_fact(note: str) -> bool:
    lowered = note.lower()
    if len(note) > 140:
        return True
    if re.search(r"\d", note):
        return True
    return any(marker in lowered for marker in NEW_FACT_MARKERS)


def _challenge_payload(user_prompt: str) -> dict[str, Any]:
    data = _dossier_inputs(user_prompt)
    block = _json_block(DOSSIER_BLOCK_RE, user_prompt, {})
    objection = _json_block(DOSSIER_OBJECTION_RE, user_prompt, {})
    note = str(objection.get("user_note") or "").strip()
    profile = data["profile"]
    history = data["history"]
    first, _ = _winner_lines(data["swarm"])
    contradictions = [c for c in (profile.get("contradictions_and_defenses") or []) if isinstance(c, dict)]
    block_id = str(block.get("id") or "verdict")
    previous = str(block.get("content") or "").strip()
    quote = ""
    for step in history:
        if isinstance(step, dict):
            if step.get("chosen_labels"):
                quote = f"в зонде {step.get('step')} был выбор «{step['chosen_labels'][0]}»"
                break
            if step.get("free_text"):
                quote = f"в зонде {step.get('step')} прозвучало «{step['free_text'][:100]}»"
                break

    if _has_new_fact(note):
        updated = "\n\n".join(
            [
                f"**Поправка по факту: {note[:220]}**",
                "Ниже — та же редакция блока с поправкой на это обстоятельство.",
                previous,
                (
                    "С учётом нового обстоятельства механизм меняется: часть веса уходит с прежней версии "
                    f"на фактическое ограничение. Ведущая гипотеза «{first.get('title') if first else 'лидер'}» "
                    "объясняет реакцию на этот факт, но перестаёт быть единственной причиной."
                ),
                (
                    "**Что это меняет в блоке:** вывод остаётся про способ принимать решение, но условие "
                    "задачи теперь включает названный факт — и проверять нужно его, а не прежнюю догадку."
                ),
            ]
        )
        reply = "\n\n".join(
            [
                f"**Вердикт: `model_miss` по блоку `{block_id}`.**",
                (
                    f"Возражение вводит факт, которого не было ни в калибровке, ни в профиле, ни в зондах: "
                    f"«{note[:300]}». Это не защита — это новая вводная, и держать прежнюю формулировку было бы упрямством."
                ),
                (
                    "Ошибка была не в тоне, а в полноте: вывод строился на ограничениях, которые этот факт "
                    "сдвигает. Ниже — полная новая редакция блока; проверять теперь нужно его."
                ),
                (
                    f"**Проверочный шаг:** выпиши, какое следствие прежнего вывода отменяется этим фактом, "
                    f"и какое остаётся. Если остаётся меньше половины — блок `{block_id}` надо пересобрать ещё раз."
                ),
            ]
        )
        return {"verdict": "model_miss", "strategist_reply": reply, "updated_content": updated}

    contradiction = contradictions[0] if contradictions else None
    declared_c = str(contradiction.get("declared", "")).strip("«»\"' ") if contradiction else ""
    observed_c = str(contradiction.get("observed_pattern", "")).strip("«»\"' ") if contradiction else ""
    defense_line = (
        f"В профиле это уже зафиксировано как `{contradiction.get('id', 'C1')}`: "
        f"«{declared_c}» против «{observed_c}», "
        f"механизм — {contradiction.get('defense_mechanism', 'рационализация')}."
        if contradiction
        else "Профиль не даёт отдельного расхождения, но структура возражения та же: причина вынесена наружу."
    )
    reply = "\n\n".join(
        [
            "**Вердикт: `resistance`, а не новый факт.**",
            (
                f"В возражении «{note[:300]}» нет ни одного проверяемого обстоятельства: ни срока, ни суммы, "
                "ни имени, ни чужого решения. Есть формулировка, которая снимает необходимость шага."
            ),
            defense_line,
            (
                f"Этот же паттерн виден в ответах: {quote or 'ты отвечал выбором, избегая формулировать сам'} — "
                "и возражение повторяет ту же логику на уровне текста."
            ),
            (
                "Что ты теряешь, удерживая эту позицию: ещё один круг откладывания. Цена фиксированная — "
                "тот же разговор, но позже и с меньшим запасом."
            ),
            (
                f"**Вопрос, на который нельзя ответить мнением:** какое конкретное действие ты сделаешь "
                f"до конца недели, если блок `{block_id}` окажется прав?"
            ),
        ]
    )
    return {"verdict": "resistance", "strategist_reply": reply, "updated_content": None}


# ═══════════════════════════════════════════════════════════════════════════
# Итерация 4: мок Агента 5 (Memory_Consolidator) — патч памяти
# ═══════════════════════════════════════════════════════════════════════════

MEMORY_MODE_RE = re.compile(r"##\s*РЕЖИМ\s*\n+\s*memory")
MEMORY_QUERY_RE = re.compile(r"##\s*ЗАПРОС ПОЛЬЗОВАТЕЛЯ\s*\(ДОСЛОВНО\)\n(.*?)\n\s*\n##", re.DOTALL)
DOSSIER_REACTIONS_RE = re.compile(
    r"##\s*(?:ФИНАЛЬНОЕ\s+)?ДОСЬЕ И РЕАКЦИИ \(JSON\)[^\n]*\n(\{.*?\})\n\s*\n##", re.DOTALL
)
MEMORY_SWARM_RE = re.compile(r"##\s*РАДАР: ИЕРАРХИЯ ПРАВДЫ \(JSON\)[^\n]*\n(\{.*?\})\n\s*\n##", re.DOTALL)
MEMORY_STRATEGY_RE = re.compile(
    r"##\s*ЭТАП 05: МАРШРУТЫ \(JSON\)[^\n]*\n.*?\n(\{.*?\})\n\s*\n##", re.DOTALL
)
NUMERIC_FACT_RE = re.compile(r"(\d+\s*(?:₽|руб|тыс|млн|месяц|недел|дн|год|лет|%)|\d{1,2}\s+[а-яё]+)", re.IGNORECASE)


def _strip_quotes(text: str) -> str:
    return str(text or "").strip().strip("«»\"' ").strip()


def _best_match(text: str, items: list[dict[str, Any]], key: str) -> tuple[dict[str, Any] | None, int]:
    """Самая похожая существующая запись по пересечению стемов: так мок не плодит дубликаты."""
    stems = _stems(text) - EMOTION_STEMS
    best: dict[str, Any] | None = None
    best_score = 0
    for item in items:
        if not isinstance(item, dict):
            continue
        overlap = len(stems & (_stems(str(item.get(key, ""))) - EMOTION_STEMS))
        if overlap > best_score:
            best, best_score = item, overlap
    return best, best_score


# Устойчивые черты: без предметной лексики кейса и без деталей одной ситуации.
ABSTRACT_TRAITS = {
    "verdict": "Склонен удерживать решение в паузе, повышая требования к готовности вместо проверяемого шага",
    "reality_vs_strategy": "Склонен планировать без расчёта запаса и обязательств, рассчитывая на будущий ресурс",
    "self_deception": "Склонен объяснять паузу внешними обстоятельствами, не проверяя собственный вклад",
    "hidden_context": "Склонен сохранять неопределённость, чтобы не вести разговор, который она откладывает",
    "leverage_action": "Склонен менять тактику вместо правила, из-за чего ситуация возвращается в исходную точку",
}
MOCK_TRAIT_LIMIT = 2
MOCK_NUANCE_LIMIT = 3
MOCK_ASSET_LIMIT = 2
# Актив без проверяемого факта — пустой комплимент: в память не попадает.
MOCK_TRACTION_RE = re.compile(
    r"\d+\s*(?:показ|просмотр|польз|клиент|оплат|плат|подписчик|пилот|заказ|заявк|обращен|"
    r"сделк|тест|интервью|компани|куп|демо|встреч|созвон)",
    re.IGNORECASE,
)
MOCK_SKILL_RE = re.compile(
    r"\b(?:python|typescript|javascript|react|sql|figma|docker|kubernetes|"
    r"ии|ai|ml|нейросет\w*|машинн\w*\s+обучен\w*|разработ\w*|программир\w*|код\w*|"
    r"веб-прилож\w*|прилож\w*|проектир\w*|архитектур\w*|дизайн\w*|маркет\w*|"
    r"продаж\w*|переговор\w*|английск\w*|язык\w*|бухгалтер\w*|юрист\w*)\b",
    re.IGNORECASE,
)
MOCK_RESILIENCE_RE = re.compile(
    r"(?:без\s+внешн\w*\s+поддержк|в\s+одиночку|сам\w*\s+(?:собра|сдела|запуст|постро|довёл|довел)|"
    r"автоном\w*|выжив\w*|аскез\w*|низк\w*\s+расход\w*|запас\w*\s+на\s+\d+|"
    r"\d+\s*(?:месяц|мес|недел)\w*\s+без\s+доход)",
    re.IGNORECASE,
)
MOCK_RESOURCE_RE = re.compile(
    r"(?:готов\w*\s+(?:договор|оффер|площадк|оборудован|инфраструктур|продукт)|"
    r"договорённост\w*|договоренност\w*|пилотн\w*\s+доступ|сервер|домен|"
    r"зарегистрирован\w*\s+(?:ООО|ИП)|юридическ\w*\s+форм|прототип\w*\s+работа)",
    re.IGNORECASE,
)
MOCK_NETWORK_RE = re.compile(
    r"(?:партнёр\w*|партнер\w*|ментор\w*|заказчик\w*|комьюнити|сообществ\w*|"
    r"знаком\w*|связ\w*|клиентск\w*\s+баз|команд\w*\s+из\s+\d+)",
    re.IGNORECASE,
)


def _memory_assets(source_text: str, existing: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[str]]:
    """Сильные стороны только из проверяемых фактов: цифры отклика, навык, автономность, ресурс, сеть."""
    assets = [item for item in existing if isinstance(item, dict)]
    text = " ".join(source_text.split())
    if not text:
        return [], []
    sentences = [part.strip(" .;") for part in re.split(r"(?<=[.!?])\s+|\n+", text) if part.strip()]
    candidates: list[dict[str, Any]] = []
    seen: list[str] = []
    for sentence in sentences:
        if len(sentence) < 12:
            continue
        category = ""
        leverage = ""
        if MOCK_TRACTION_RE.search(sentence):
            category = "traction"
            leverage = "Проверить платёжеспособный спрос до необратимого шага: цифры уже есть"
        elif MOCK_SKILL_RE.search(sentence):
            category = "skill"
            leverage = "Закрыть первый платный результат своими руками, не покупая подрядчика"
        elif MOCK_RESILIENCE_RE.search(sentence):
            category = "resilience"
            leverage = "Опора для расчёта: сколько шагов можно продержаться без внешнего финансирования"
        elif MOCK_RESOURCE_RE.search(sentence):
            category = "resource"
            leverage = "Сокращает время до первого результата: инфраструктура уже готова"
        elif MOCK_NETWORK_RE.search(sentence):
            category = "network"
            leverage = "Даёт доступ к клиентам и проверке без холодного старта"
        if not category:
            continue
        asset_text = _clip_text(sentence, 220)
        evidence = _clip_text(sentence, 300)
        if any(len(_stems(asset_text) & _stems(seen_item)) >= 3 for seen_item in seen):
            continue
        seen.append(asset_text)
        candidates.append(
            {
                "category": category,
                "asset": asset_text,
                "leverage_potential": leverage,
                "evidence": evidence,
            }
        )
    ops: list[dict[str, Any]] = []
    learnings: list[str] = []
    for candidate in candidates[:MOCK_ASSET_LIMIT]:
        match, score = _best_match(candidate["asset"], assets, "asset")
        if match and score >= 3 and match.get("id"):
            ops.append(
                {
                    "op": "reinforce",
                    "item_id": match["id"],
                    "evidence": candidate["evidence"],
                    "reason": "в сессии появилось новое доказательство уже известного актива",
                }
            )
            learnings.append(f"Актив {match['id']} подтверждён новым фактом: {candidate['evidence'][:100]}.")
        else:
            ops.append(
                {
                    "op": "add",
                    **candidate,
                    "reason": "проверяемый факт сессии: конкретное умение, цифры отклика или готовый ресурс",
                }
            )
            learnings.append(f"Новый актив ({candidate['category']}): {candidate['asset'][:110]}.")
    return ops, learnings


def _memory_payload(user_prompt: str) -> dict[str, Any]:
    """Детерминированный патч: hit → reinforce, resistance → противоречие, новый факт → nuance."""
    profile = _extract_profile(user_prompt)
    dossier = _json_block(DOSSIER_REACTIONS_RE, user_prompt, {})
    history = _json_block(HISTORY_JSON_RE, user_prompt, [])
    query_match = MEMORY_QUERY_RE.search(user_prompt)
    raw_query = query_match.group(1).strip() if query_match else ""
    radar = _json_block(MEMORY_SWARM_RE, user_prompt, {})
    excluded_titles = [
        str(item.get("title") or "")
        for item in (radar.get("EXCLUDED_HYPOTHESES") or [])
        if isinstance(item, dict)
    ]

    traits = [t for t in (profile.get("traits_and_cognitive") or []) if isinstance(t, dict)]
    contradictions = [c for c in (profile.get("contradictions_and_defenses") or []) if isinstance(c, dict)]
    blind_spots = [b for b in (profile.get("blind_spots") or []) if isinstance(b, dict)]
    nuances = [n for n in (profile.get("life_nuances") or []) if isinstance(n, dict)]
    assets = [a for a in (profile.get("assets_and_superpowers") or []) if isinstance(a, dict)]
    blocks = [
        b
        for b in (dossier.get("final_dossier_blocks") or dossier.get("blocks") or [])
        if isinstance(b, dict)
    ]

    trait_ops: list[dict[str, Any]] = []
    nuance_ops: list[dict[str, Any]] = []
    contradiction_ops: list[dict[str, Any]] = []
    blind_spot_ops: list[dict[str, Any]] = []
    asset_ops: list[dict[str, Any]] = []
    learnings: list[str] = []

    strategy = _json_block(MEMORY_STRATEGY_RE, user_prompt, {})
    selected_route = strategy.get("selected_route") if isinstance(strategy.get("selected_route"), dict) else {}
    route_id = str(selected_route.get("id") or strategy.get("selected_route_id") or "").strip()
    route_note = str(strategy.get("user_route_note") or "").strip()
    hard_lines = [str(item).strip() for item in (strategy.get("hard_constraints_summary") or []) if str(item).strip()]

    reinforced_traits: set[str] = set()
    added_traits: list[str] = []
    if route_id:
        route_verdict = str(selected_route.get("feasibility_verdict") or "").strip()
        local_route = route_verdict == "viable_now" and route_id == "R2"
        label = (
            "Предпочитает локальный обратимый шаг внутри существующих ограничений вместо резкого разрыва"
            if local_route
            else "Склонен менять условия задачи системно, а не подстраиваться под существующую рамку"
        )
        reason = (
            f"на этапе 05 человек выбрал маршрут {route_id} «{str(selected_route.get('title') or '')[:110]}»"
            + (f" с уточнением «{route_note[:90]}»" if route_note else "")
            + " — это поведенческий сигнал, а не оценка сверху"
        )
        match, score = _best_match(label, traits, "label")
        if score >= 3 and match and match.get("id") and match["id"] not in reinforced_traits:
            reinforced_traits.add(match["id"])
            trait_ops.append(
                {"op": "reinforce", "item_id": match["id"], "label": None, "reason": reason}
            )
            learnings.append(
                f"Выбор маршрута {route_id} подтвердил уже известный способ действовать: "
                f"{str(match.get('label', ''))[:110]}."
            )
        elif score < 3 and label not in added_traits and len(added_traits) < MOCK_TRAIT_LIMIT:
            added_traits.append(label)
            trait_ops.append({"op": "add", "label": label, "reason": reason})
            learnings.append(f"Выбор маршрута {route_id} показал предпочитаемый способ действовать: {label[:110]}.")

    # Рациональная защита от невосполнимого ущерба — факт среды, а не черта личности.
    route_risky = (
        str(selected_route.get("feasibility_verdict") or "") in risk_boundary.RISK_VERDICTS
        or bool(
            risk_boundary.IRREVERSIBLE_RISK_RE.search(
                " ".join(
                    str(selected_route.get(key) or "")
                    for key in ("title", "core_mechanism", "honest_cost_and_risks", "first_condition")
                )
            )
        )
    )
    def known_fact(line: str) -> bool:
        return any(
            len(_stems(line) & _stems(str(item.get("fact", "")))) >= 3 for item in nuances
        )

    risk_line = next(
        (
            line
            for line in hard_lines
            if risk_boundary.IRREVERSIBLE_RISK_RE.search(line) and not known_fact(line)
        ),
        "",
    )
    if route_id and route_risky and risk_line:
        category = (
            "obligations"
            if re.search(r"ребен|ребён|дочь|сын|жиль|аренд|иждивен|опек", risk_line, re.IGNORECASE)
            else "finance"
            if re.search(r"доход|работ|долг|кредит|деньг", risk_line, re.IGNORECASE)
            else "health"
        )
        nuance_ops.append(
            {
                "op": "add",
                "category": category,
                "fact": (
                    f"Средовое ограничение безопасности: {risk_line[:220]}. Осторожность здесь — "
                    "защита от невосполнимого ущерба, а не требование нулевого риска."
                ),
                "impact_weight": "high",
                "reason": f"жёсткое ограничение из этапа 05 при выбранном маршруте {route_id}",
            }
        )
        learnings.append(f"Ограничение среды зафиксировано как защита, а не как черта: {risk_line[:100]}.")

    for block in blocks:
        if block.get("feedback") != "hit":
            continue
        content = str(block.get("content_excerpt") or block.get("content") or "")
        match, score = _best_match(f"{block.get('title', '')} {content}", traits, "label")
        if match and score >= 3:
            if match.get("id") and match["id"] not in reinforced_traits:
                reinforced_traits.add(match["id"])
                trait_ops.append(
                    {
                        "op": "reinforce",
                        "item_id": match["id"],
                        "label": None,
                        "reason": f"пользователь подтвердил блок `{block.get('id')}` — «в точку»",
                    }
                )
                learnings.append(f"Подтвердился устойчивый паттерн: {str(match.get('label', ''))[:120]}.")
            continue
        # Новая черта — только кросс-ситуативная формулировка, без деталей этого кейса.
        label = ABSTRACT_TRAITS.get(str(block.get("id")))
        if not label or label in added_traits or len(added_traits) >= MOCK_TRAIT_LIMIT:
            continue
        if any(len(_stems(label) & _stems(title)) >= 3 for title in excluded_titles if title):
            continue
        added_traits.append(label)
        trait_ops.append(
            {
                "op": "add",
                "label": label,
                "reason": f"блок `{block.get('id')}` подтверждён человеком, формулировка перенесена на уровень паттерна",
            }
        )
        learnings.append(f"Новый устойчивый паттерн: {label[:120]}.")

    reinforced_contradictions: set[str] = set()
    new_fact_added = False
    for block in blocks:
        for interaction in block.get("interactions") or []:
            if not isinstance(interaction, dict) or interaction.get("type") != "challenge":
                continue
            note = str(interaction.get("user_note") or "").strip()
            mode = interaction.get("mode")
            reply = str(interaction.get("strategist_reply") or "")
            if mode == "resistance":
                match, score = _best_match(f"{note} {reply}", contradictions, "declared")
                if match and match.get("id") and match["id"] not in reinforced_contradictions:
                    reinforced_contradictions.add(match["id"])
                    contradiction_ops.append(
                        {
                            "op": "reinforce",
                            "item_id": match["id"],
                            "reason": f"на блоке `{block.get('id')}` возражение «{note[:120]}» квалифицировано как защита",
                        }
                    )
                    learnings.append(
                        f"Защитный механизм подтверждён: возражение «{note[:90]}» — часть паттерна, а не новый факт."
                    )
                elif not match and note:
                    contradiction_ops.append(
                        {
                            "op": "add",
                            "declared": _strip_quotes(note)[:240] or "Возражение против вывода",
                            "observed_pattern": (
                                "За сессию ни одного проверяемого шага: только выборы вариантов и возражения "
                                "без срока, суммы или решения"
                            ),
                            "defense_mechanism": "Спор вместо действия: аргумент без проверяемого обстоятельства",
                            "reason": f"на возражение по блоку `{block.get('id')}` стратег ответил resistance",
                        }
                    )
                    learnings.append(f"Новая защита от вывода: «{_strip_quotes(note)[:110]}».")
            elif mode == "model_miss":
                match = next(
                    (
                        nuance
                        for nuance in nuances
                        if note and len(_stems(note) & _stems(str(nuance.get("fact", "")))) >= 2
                    ),
                    None,
                )
                if match and match.get("id"):
                    nuance_ops.append(
                        {
                            "op": "update_fact",
                            "item_id": match["id"],
                            "fact": note[:300],
                            "reason": f"человек поправил факт в блоке `{block.get('id')}`: это новый факт, а не защита",
                        }
                    )
                elif not new_fact_added and note:
                    nuance_ops.append(
                        {
                            "op": "add",
                            "category": "finance" if NUMERIC_FACT_RE.search(note) else "career",
                            "fact": note[:300],
                            "impact_weight": "high" if NUMERIC_FACT_RE.search(note) else "medium",
                            "reason": f"новый факт, названный в возражении по блоку `{block.get('id')}`",
                        }
                    )
                    new_fact_added = True
                if note:
                    learnings.append(f"Вывод скорректирован новым фактом: «{note[:110]}».")

    # Свободный текст зондов с числами — тоже факт реальности, если такого ещё нет.
    if not new_fact_added:
        for step in history:
            if not isinstance(step, dict):
                continue
            free_text = str(step.get("free_text") or "").strip()
            if not free_text or not NUMERIC_FACT_RE.search(free_text):
                continue
            already = any(len(_stems(free_text) & _stems(str(n.get("fact", "")))) >= 3 for n in nuances)
            if already:
                continue
            nuance_ops.append(
                {
                    "op": "add",
                    "category": "finance",
                    "fact": free_text[:300],
                    "impact_weight": "high",
                    "reason": f"человек назвал проверяемое число в зонде {step.get('step')}",
                }
            )
            learnings.append(f"Уточнился факт реальности из зонда {step.get('step')}: «{free_text[:110]}».")
            new_fact_added = True
            break

    # Активы ищем по словам самого человека: запрос, свободные ответы зондов, реакции на досье.
    asset_source = "\n".join(
        [raw_query]
        + [str(step.get("free_text") or "") for step in history if isinstance(step, dict)]
        + [
            str(interaction.get("user_note") or "")
            for block in blocks
            for interaction in block.get("interactions") or []
            if isinstance(interaction, dict)
        ]
    )
    asset_ops, asset_learnings = _memory_assets(asset_source, assets)
    learnings.extend(asset_learnings)

    hidden_hit = any(
        block.get("id") == "hidden_context" and block.get("feedback") == "hit" for block in blocks
    )
    if hidden_hit:
        latent = next((spot for spot in blind_spots if spot.get("status") in (None, "latent")), None)
        if latent and latent.get("id"):
            blind_spot_ops.append(
                {
                    "op": "promote_to_confirmed",
                    "item_id": latent["id"],
                    "reason": "человек подтвердил блок про скрытую выгоду — слепое пятно перестало быть догадкой",
                }
            )
            learnings.append(f"Слепое пятно {latent['id']} подтверждено самим человеком.")

    if not learnings:
        learnings.append("Сессия не дала нового устойчивого знания: профиль не меняется.")

    return {
        "trait_ops": trait_ops,
        "nuance_ops": nuance_ops,
        "contradiction_ops": contradiction_ops,
        "blind_spot_ops": blind_spot_ops,
        "asset_ops": asset_ops,
        "learnings_summary": learnings[:4],
    }
