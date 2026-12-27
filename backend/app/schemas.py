"""Контракты данных Итерации 1.

Здесь живёт единственный источник правды о форме данных:
  * ``Agent1Output``  — то, что обязана вернуть LLM (контекст-анализ + пакет калибровки);
  * ``SessionFile``   — пошаговый лог сессии, который клиент присылает целиком;
  * ``FinalContextPayload`` — итог этапа, который передаётся дальше по системе.

Pydantic-модели одновременно являются JSON Schema для реальной LLM:
``Agent1Output.model_json_schema()`` отдаётся в ``llm_client.call_structured``.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Annotated, Any, Literal

from pydantic import AliasChoices, BaseModel, BeforeValidator, ConfigDict, Field, field_validator, model_validator

SCHEMA_VERSION = "1.1.0"

Severity = Literal["low", "medium", "high"]
Impact = Literal["critical", "important", "nice_to_know"]
ChipMode = Literal["single", "multi"]

LinguisticMarkerKind = Literal[
    "passive_voice",
    "responsibility_shift",
    "absolutism",
    "catastrophizing",
    "hedging",
    "external_attribution",
    "omission",
    "urgency_signal",
    "self_deprecation",
]

StuckType = Literal[
    "choice_between_options",
    "execution_stall",
    "no_clarity",
    "fear_block",
    "negotiation_conflict",
    "resource_exhaustion",
    "avoidance",
]

Urgency = Literal["low", "medium", "high", "critical"]

# ── Итерация 2: рой гипотез, зонды, веса ─────────────────────────────────────
SwarmSlice = Literal[
    "root_reframing",
    "economics_and_resources",
    "strategy_and_mechanics",
    "risk_and_constraints",
    "cognitive_trap",
    "hidden_payoff",
]
# Старые имена срезов: сессии и LLM-ответы, записанные до апгрейда, читаются без миграции файлов.
LEGACY_SWARM_SLICES: dict[str, str] = {
    "root_anomaly_and_reframing": "root_reframing",
    "attribution_and_illusions": "cognitive_trap",
    "hidden_context_and_payoff": "hidden_payoff",
    "reality_and_resources": "economics_and_resources",
}
SWARM_SLICE_VALUES: frozenset[str] = frozenset(
    {
        "root_reframing",
        "economics_and_resources",
        "strategy_and_mechanics",
        "risk_and_constraints",
        "cognitive_trap",
        "hidden_payoff",
    }
)
DEFAULT_SWARM_SLICE = "strategy_and_mechanics"


def safe_swarm_slice(value: object) -> str:
    """Fail-open: неизвестный/опечатанный срез не должен ронять ответ LLM.

    Сначала читаем legacy-имена, затем проверяем допустимый enum. Всё остальное уходит
    в безопасную нейтральную категорию — гипотеза остаётся в рое, просто без точного среза.
    """
    raw = str(value or "").strip()
    mapped = LEGACY_SWARM_SLICES.get(raw, raw)
    return mapped if mapped in SWARM_SLICE_VALUES else DEFAULT_SWARM_SLICE


HypothesisStatus = Literal["active", "confirmed", "eliminated", "winner"]


def _migrate_hypotheses_count(value: Any) -> Any:
    """Старые размеры роя 8/16/32 → безопасный дефолт 12, допустимые 6/12/18 не трогаем."""
    if isinstance(value, str) and value.strip().isdigit():
        value = int(value.strip())
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return 12 if value in {8, 16, 32} else value


HypothesesCount = Annotated[Literal[6, 12, 18], BeforeValidator(_migrate_hypotheses_count)]
ProbeType = Literal["provocation_cards", "direct_fork", "clarify_miss"]
Agent3ProbeType = Literal["provocation_cards", "direct_fork"]
Verdict = Literal["refute_hard", "refute_soft", "neutral", "support_soft", "support_hard"]
StopStatus = Literal["completed_early", "max_probes_reached"]

# ── Итерация 3: стратегическое досье и его оспаривание ──────────────────────
DossierBlockId = Literal[
    "verdict",
    "reality_vs_strategy",
    "self_deception",
    "hidden_context",
    "root_reframing",
    "failure_modes",
    "leverage_action",
]
# Источник сигнала: грубый UI-чипс или дословный факт пользователя.
# Чипс — это тег из предложенных вариантов, а не прямая речь: свободный текст его уточняет.
SignalSource = Literal["APPROXIMATE_UI_CHIP", "VERBATIM_USER_FACT", "PROFILE_RECORD"]
DossierStatus = Literal["pending", "ready"]
DossierFeedback = Literal["hit", "challenged"]
DossierAction = Literal["hit", "deep_dive", "challenge"]
DossierInteractionType = Literal["challenge", "deep_dive"]
# вердикт кросс-экзамена: сопротивление пользователя или промах модели
CrossExamMode = Literal["resistance", "model_miss"]

# Все возможные блоки досье (3–5 в сессии выбирает план по сигналу Радара)
DOSSIER_BLOCK_IDS: tuple[str, ...] = (
    "verdict",
    "reality_vs_strategy",
    "self_deception",
    "hidden_context",
    "root_reframing",
    "failure_modes",
    "leverage_action",
)
DOSSIER_MANDATORY_BLOCK_IDS: tuple[str, ...] = ("verdict", "reality_vs_strategy", "leverage_action")
DOSSIER_BLOCK_TITLES: dict[str, str] = {
    "verdict": "Вердикт: истинный источник боли",
    "reality_vs_strategy": "Конфликт реальности и стратегии",
    "self_deception": "Анатомия ловушки и самообмана",
    "hidden_context": "Скрытый контекст и вторичная выгода",
    "root_reframing": "Смена рамки / Истинный узел",
    "failure_modes": "Где план сломается",
    "leverage_action": "Стратегический рычаг",
}


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


# ─────────────────────────────────────────────────────────────────────────────
# Слой 1. Профиль пользователя: 5 слоёв памяти + TTL и patch-движок (Итерация 4, шаг 2/3)
# ─────────────────────────────────────────────────────────────────────────────

ProfileSource = Literal["inferred", "user_edited"]
LifeCategory = Literal["finance", "relationships", "health", "career", "obligations"]
AssetCategory = Literal["skill", "traction", "resilience", "resource", "network"]
ImpactWeight = Literal["low", "medium", "high"]
ContradictionStatus = Literal["active", "resolved", "rejected_by_user"]
BlindSpotStatus = Literal["latent", "testing", "confirmed", "rejected"]

# Старые категории профиля (Итерация 1) → канон Итерации 4. Читаем оба варианта, пишем канон.
LEGACY_CATEGORY_MAP: dict[str, str] = {
    "money": "finance",
    "housing": "finance",
    "family": "relationships",
    "health": "health",
    "energy": "health",
    "work": "career",
    "employment": "career",
    "options": "career",
    "dependents": "obligations",
    "other": "obligations",
}
IMPACT_FROM_INT = {1: "low", 2: "low", 3: "medium", 4: "high", 5: "high"}
IMPACT_TO_INT = {"low": 1, "medium": 3, "high": 5}
IMPACT_RANK = {"low": 1, "medium": 2, "high": 3}


def _as_utc(moment: datetime) -> datetime:
    """Сравнение TTL не должно падать на naive datetime из старых файлов и промптов."""
    return moment.replace(tzinfo=timezone.utc) if moment.tzinfo is None else moment


def _coerce_category(raw: object) -> str:
    """Принимает и канон, и старые названия категорий (dependents, energy, housing…)."""
    value = str(raw or "").strip().lower()
    if value in ("finance", "relationships", "health", "career", "obligations"):
        return value
    return LEGACY_CATEGORY_MAP.get(value, "obligations")


def _coerce_impact(raw: object) -> str:
    """Старый профиль хранил вес числом 1..5, новый — low/medium/high."""
    if isinstance(raw, bool):
        return "medium"
    if isinstance(raw, (int, float)):
        return IMPACT_FROM_INT.get(int(round(raw)), "medium")
    value = str(raw or "").strip().lower()
    if value in IMPACT_TO_INT:
        return value
    return "medium"


class Trait(BaseModel):
    """Устойчивая черта или когнитивный паттерн."""

    model_config = ConfigDict(extra="ignore")

    id: str
    label: str
    confidence: float = Field(ge=0.0, le=1.0)
    evidence_count: int = Field(default=1, ge=0)
    source: ProfileSource = "inferred"
    created_at: datetime | None = None
    last_updated: datetime | None = None


class LifeNuance(BaseModel):
    """Жизненный нюанс с TTL: объективное обстоятельство, а не оценка."""

    model_config = ConfigDict(extra="ignore")

    id: str
    category: LifeCategory
    fact: str
    impact_weight: ImpactWeight = "medium"
    verified_by_user: bool = False
    created_at: datetime | None = None
    last_updated: datetime | None = None
    expires_at: datetime | None = Field(default=None, description="null — факт бессрочный")

    @field_validator("category", mode="before")
    @classmethod
    def _legacy_category(cls, value: object) -> str:
        return _coerce_category(value)

    @field_validator("impact_weight", mode="before")
    @classmethod
    def _legacy_impact(cls, value: object) -> str:
        return _coerce_impact(value)

    def is_expired(self, now: datetime | None = None) -> bool:
        if self.expires_at is None:
            return False
        return _as_utc(self.expires_at) <= _as_utc(now or utc_now())

    def is_current(self, now: datetime | None = None) -> bool:
        return not self.is_expired(now)


class Contradiction(BaseModel):
    """Расхождение «декларирует / делает» вместе с защитным механизмом."""

    model_config = ConfigDict(extra="ignore")

    id: str
    declared: str
    observed_pattern: str
    defense_mechanism: str
    # Легаси-записи без поля читаются как «противоречие без единого спора»: 15%, а не 50%.
    resistance_level: float = Field(default=0.15, ge=0.0, le=1.0)
    evidence_count: int = Field(default=1, ge=0)
    status: ContradictionStatus = "active"
    last_updated: datetime | None = None


class BlindSpot(BaseModel):
    """Латентное подозрение: гипотеза, которую нельзя подавать как факт."""

    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    id: str
    domain: str
    hypothesis: str = Field(validation_alias=AliasChoices("hypothesis", "note"))
    confidence: float = Field(default=0.25, ge=0.0, le=1.0)
    status: BlindSpotStatus = "latent"
    last_updated: datetime | None = None


class AssetAndSuperpower(BaseModel):
    """Доказанная сильная сторона: навык, трекшн, резерв прочности, ресурс или сеть.

    Отличие от ``Trait``: актив — это то, на что можно опереться в решении, и он обязан
    иметь проверяемое доказательство. Пустые комплименты и оценки без факта сюда не попадают.
    """

    model_config = ConfigDict(extra="ignore")

    id: str
    category: AssetCategory
    asset: str = Field(max_length=500, description="Что именно умеет или имеет человек — одной фразой")
    leverage_potential: str = Field(
        default="", max_length=800, description="Как этот актив можно использовать в текущей ситуации"
    )
    evidence: str = Field(default="", max_length=800, description="Проверяемый факт: цифра, срок, чужие действия")
    confidence: float = Field(default=0.65, ge=0.0, le=1.0)
    source: ProfileSource = "inferred"
    created_at: datetime | None = None
    last_updated: datetime | None = None


class ProfileTombstone(BaseModel):
    """След ручного удаления: снимок профиля не должен воскрешать удалённые записи."""

    layer: str
    item_id: str
    at: datetime = Field(default_factory=utc_now)


class UserProfile(BaseModel):
    schema_version: str = SCHEMA_VERSION
    user_id: str
    updated_at: datetime | None = None
    note: str | None = None
    traits_and_cognitive: list[Trait] = Field(default_factory=list)
    life_nuances: list[LifeNuance] = Field(default_factory=list)
    contradictions_and_defenses: list[Contradiction] = Field(default_factory=list)
    blind_spots: list[BlindSpot] = Field(default_factory=list)
    assets_and_superpowers: list[AssetAndSuperpower] = Field(default_factory=list)
    deleted_items: list[ProfileTombstone] = Field(default_factory=list)

    @model_validator(mode="after")
    def _stamp_timestamps(self) -> "UserProfile":
        """Старый профиль не знал created_at/last_updated — подставляем дату файла, чтобы UI не показывал пустоту."""
        stamp = self.updated_at or utc_now()
        for item in [*self.traits_and_cognitive, *self.life_nuances, *self.assets_and_superpowers]:
            if item.created_at is None:
                item.created_at = stamp
            if item.last_updated is None:
                item.last_updated = stamp
        for contradiction in self.contradictions_and_defenses:
            if contradiction.last_updated is None:
                contradiction.last_updated = stamp
        for spot in self.blind_spots:
            if spot.last_updated is None:
                spot.last_updated = stamp
        return self


class LifeNuanceView(BaseModel):
    """Нюанс для API: TTL считается на момент ответа, а не хранится в файле."""

    model_config = ConfigDict(extra="ignore")

    id: str
    category: LifeCategory
    fact: str
    impact_weight: ImpactWeight
    verified_by_user: bool
    created_at: datetime | None = None
    last_updated: datetime | None = None
    expires_at: datetime | None = None
    is_expired: bool = False

    @classmethod
    def from_nuance(cls, nuance: LifeNuance, now: datetime | None = None) -> "LifeNuanceView":
        return cls(**nuance.model_dump(), is_expired=nuance.is_expired(now))


ProfileMode = Literal["demo", "fresh"]


class ProfileView(BaseModel):
    """Все пять слоёв для «Памяти» + актуальность фактов."""

    schema_version: str
    mode: ProfileMode = "fresh"
    user_id: str
    updated_at: datetime | None = None
    note: str | None = None
    traits_and_cognitive: list[Trait] = Field(default_factory=list)
    life_nuances: list[LifeNuanceView] = Field(default_factory=list)
    contradictions_and_defenses: list[Contradiction] = Field(default_factory=list)
    blind_spots: list[BlindSpot] = Field(default_factory=list)
    assets_and_superpowers: list[AssetAndSuperpower] = Field(default_factory=list)
    # следы ручных удалений: снимок из браузера не должен воскрешать удалённое
    deleted_items: list[ProfileTombstone] = Field(default_factory=list)

    @classmethod
    def from_profile(
        cls,
        profile: UserProfile,
        now: datetime | None = None,
        mode: str = "fresh",
    ) -> "ProfileView":
        moment = now or utc_now()
        return cls(
            schema_version=profile.schema_version,
            mode="demo" if mode == "demo" else "fresh",
            user_id=profile.user_id,
            updated_at=profile.updated_at,
            note=profile.note,
            traits_and_cognitive=list(profile.traits_and_cognitive),
            life_nuances=[LifeNuanceView.from_nuance(nuance, moment) for nuance in profile.life_nuances],
            contradictions_and_defenses=list(profile.contradictions_and_defenses),
            blind_spots=list(profile.blind_spots),
            assets_and_superpowers=list(profile.assets_and_superpowers),
            deleted_items=list(profile.deleted_items),
        )


# ─────────────────────────────────────────────────────────────────────────────
# Слой 2. Выход Агента 1 — первичный разбор + пакет калибровки
# ─────────────────────────────────────────────────────────────────────────────


class LinguisticMarker(BaseModel):
    quote: str = Field(description="Дословный фрагмент запроса пользователя")
    kind: LinguisticMarkerKind
    label: str = Field(description="Короткое название типа маркера по-русски")
    read: str = Field(description="Что маркер означает на практике: что человек прячет, перекладывает или преувеличивает")
    severity: Severity


class ProfileContradiction(BaseModel):
    profile_ref: str = Field(description="Ссылка на профиль, например contradictions_and_defenses.C1")
    declared: str
    observed: str
    note: str = Field(description="Чем именно запрос задевает это расхождение и что это даёт для понимания ситуации")


class ContextGap(BaseModel):
    id: str = Field(description="snake_case, латиница")
    gap: str = Field(description="Какой жёсткой вводной не хватает — одной фразой")
    why_it_matters: str = Field(description="Как этот неизвестный факт меняет картину решения")
    impact: Impact
    covered_by_profile: bool = Field(
        default=False,
        description="true, если профиль уже даёт ответ; такой пробел НЕ должен превращаться в вопрос пользователю",
    )


class KnownFact(BaseModel):
    source_layer: Literal["traits_and_cognitive", "life_nuances", "contradictions_and_defenses", "blind_spots"]
    source_id: str
    category: str | None = Field(default=None, description="Для life_nuances: finance / dependents / housing / employment / energy / options")
    fact: str
    why_used: str = Field(description="Почему этот факт профиля использован и почему о нём не спрашиваем")
    stale: bool = Field(default=False, description="true, если срок актуальности факта истёк и его надо перепроверить")


class InitialExtraction(BaseModel):
    domain: str = Field(description="Домен проблемы человеческим языком, по-русски")
    domain_tags: list[str] = Field(default_factory=list, description="2–4 коротких тега: найм, семья, деньги, продукт")
    stuck_type: StuckType
    stuck_type_note: str = Field(description="Тип тупика человеческим языком + на что он указывает")
    urgency: Urgency
    urgency_note: str = Field(description="Что говорит запрос о сроке; если срока нет — так и сказать")
    situation_oneline: str = Field(description="Жёсткая переформулировка ситуации в одну строку")
    explicit_facts: list[str] = Field(default_factory=list, description="Только то, что сказано прямо. Без домыслов")
    stakes_guess: str = Field(description="Что поставлено на карту по версии пользователя и где он это преуменьшает")
    linguistic_markers: list[LinguisticMarker] = Field(default_factory=list)
    contradictions: list[ProfileContradiction] = Field(default_factory=list)
    context_gaps: list[ContextGap] = Field(default_factory=list)
    known_from_profile: list[KnownFact] = Field(default_factory=list)
    self_reported_admissions: list["SelfReportedAdmission"] = Field(
        default_factory=list,
        max_length=6,
        description="Тезисы, которые пользователь уже сам назвал вслух: их запрещено подавать как открытие",
    )
    structural_anomalies: list["StructuralAnomaly"] = Field(
        default_factory=list,
        max_length=6,
        description="Кричащие нестыковки и пропущенные корневые причины: обязательный материал первого среза",
    )


class SelfReportedAdmission(BaseModel):
    """Тезис, который человек уже сам осознал и произнёс.

    Такое нельзя продавать обратно как «инсайт»: правило «Анти-Попугай» запрещает
    делать из этого гипотезу срезов атрибуции и скрытой выгоды.
    """

    model_config = ConfigDict(extra="ignore")

    thesis: str = Field(default="", max_length=300, description="Что человек уже сам признал, одной фразой")
    evidence: str = Field(
        default="",
        max_length=400,
        description="Дословная цитата из запроса, открытого ответа или профиля — не пересказ",
    )
    source: Literal["query", "calibration", "profile"] = "query"


class StructuralAnomaly(BaseModel):
    """Нестыковка в данных пользователя или пропущенная корневая причина.

    Именно эти аномалии обязан атаковать первый срез роя: запрос может быть
    фасадом, а не задачей.
    """

    model_config = ConfigDict(extra="ignore")

    id: str = Field(min_length=2, max_length=40, description="snake_case, латиница")
    anomaly: str = Field(default="", max_length=400, description="Что не сходится или чего нет в данных")
    why_it_matters: str = Field(
        default="",
        max_length=400,
        description="Почему это фундамент, а не деталь: что рушится, если аномалия верна",
    )
    severity: Severity = "high"
    kind: Literal[
        "unexplained_survival",
        "abstract_plan",
        "broken_foundation",
        "missing_root",
        "other",
    ] = "other"


class ResolvedAnomaly(BaseModel):
    """Аномалия, которую пользователь фактически объяснил в воронке парадоксов.

    ``structural_anomalies`` после синтеза содержит только открытые пробелы, а этот список —
    установленные факты. Агент 2 не имеет права строить по ним гипотезы «источник не назван».
    """

    model_config = ConfigDict(extra="ignore")

    id: str = Field(min_length=2, max_length=40)
    anomaly: str = Field(default="", max_length=400)
    resolved_fact: str = Field(
        default="",
        max_length=500,
        description="Что именно вскрыл пользователь: факт, который закрывает аномалию",
    )
    severity: Severity = "medium"
    kind: Literal[
        "unexplained_survival",
        "abstract_plan",
        "broken_foundation",
        "missing_root",
        "other",
    ] = "other"


class ChipOption(BaseModel):
    id: str = Field(description="snake_case, латиница, уникален внутри группы")
    label: str = Field(min_length=1, max_length=40, description="1–3 слова, без знаков препинания в конце")


class ChipGroup(BaseModel):
    id: str = Field(description="snake_case, латиница, уникален в рамках сессии")
    parameter: str = Field(description="Название параметра реальности, например «Финансовая подушка»")
    why_it_matters: str = Field(description="Одна жёсткая фраза: как этот параметр меняет решение")
    mode: ChipMode = "single"
    options: list[ChipOption] = Field(default_factory=list, max_length=4)
    profile_hint: str | None = Field(
        default=None,
        max_length=240,
        description="Что профиль уже знает об этом факте: чипс предлагается к подтверждению, а не спрашивается вслепую",
    )
    profile_fact_id: str | None = Field(
        default=None,
        max_length=60,
        description="ID факта профиля, из которого собран profile_hint — чтобы контекст не потерял подтверждённую вводную",
    )


class OptionalQuestion(BaseModel):
    id: str = Field(description="snake_case, латиница")
    question: str = Field(description="Острый открытый микро-вопрос, 1 предложение")
    why_this_stings: str = Field(description="Что именно зонд проверяет и какую слепую зону бьёт")
    placeholder: str = Field(description="Подсказка в поле ввода, не подменяющая ответ")


class CalibrationSchema(BaseModel):
    intro: str = Field(default="", description="Одна строка: зачем эти параметры и почему их мало")
    chip_groups: list[ChipGroup] = Field(default_factory=list, max_length=5)
    # Этап 1 больше не задаёт открытые вопросы: они переехали в «Воронку парадоксов».
    # Поле оставлено для обратной совместимости старых сессий и всегда может быть пустым.
    optional_questions: list[OptionalQuestion] = Field(default_factory=list, max_length=2)


class Agent1Output(BaseModel):
    """Ровно то, что должна вернуть LLM по JSON Schema."""

    model_config = ConfigDict(extra="ignore")

    initial_extraction: InitialExtraction
    calibration_schema: CalibrationSchema


# ─────────────────────────────────────────────────────────────────────────────
# Слой 3. Ответы калибровки и итоговый payload
# ─────────────────────────────────────────────────────────────────────────────


class CalibrationAnswers(BaseModel):
    selected_chips: dict[str, list[str]] = Field(default_factory=dict)
    optional_answers: dict[str, str] = Field(default_factory=dict)
    skipped: bool = False
    submitted_at: datetime = Field(default_factory=utc_now)


class ConstraintEntry(BaseModel):
    parameter: str
    parameter_id: str
    chip_group_id: str | None = Field(
        default=None,
        description="ID группы чипсов, к которой жёстко привязан ответ; не позиция в массиве",
    )
    chip_group_label: str | None = Field(
        default=None,
        description="Человеческая метка той же группы чипсов (chip_group.parameter)",
    )
    answers: list[str] = Field(default_factory=list, description="Выбранные формулировки, человеческим языком")
    source: Literal["calibration", "profile", "query"]
    signal_source: SignalSource = Field(
        default="APPROXIMATE_UI_CHIP",
        description=(
            "APPROXIMATE_UI_CHIP — огрублённый выбор из готовых вариантов; PROFILE_RECORD — запись профиля. "
            "Дословный текст пользователя приходит отдельно с VERBATIM_USER_FACT и уточняет чипс."
        ),
    )
    answered: bool = True
    status: Literal["confirmed", "not_provided"] = "confirmed"
    note: str | None = None


class ProfileFactInPlay(BaseModel):
    layer: Literal["traits_and_cognitive", "life_nuances", "contradictions_and_defenses", "blind_spots"]
    id: str
    headline: str
    detail: str | None = None
    weight: str | None = None
    why_it_matters: str
    stale: bool = False


class OpenAnswerRead(BaseModel):
    question_id: str
    question: str
    answer: str | None = None
    probes: str
    read: str
    signal_source: SignalSource = Field(
        default="VERBATIM_USER_FACT",
        description="Ответ своими словами — дословный факт, он сильнее любого чипса",
    )


NOT_PROVIDED_STATUS = "NOT_PROVIDED_BY_USER"


class NotProvidedField(BaseModel):
    """Пропуск в калибровке, сериализованный явно.

    Ключевая идея фикс-итерации: «пользователь не ответил» — это неизвестность,
    а не ноль и не отрицательный факт. Поле нельзя молча выкидывать из контекста.
    """

    field: str = Field(description="id группы чипсов или открытого вопроса")
    parameter: str = Field(description="Человеческое название параметра или текст вопроса")
    kind: Literal["calibration_chip", "open_question"]
    status: Literal["NOT_PROVIDED_BY_USER"] = NOT_PROVIDED_STATUS
    meaning: str = (
        "Пользователь не указал данные. НЕ считать нулем, отсутствием или отрицательным ответом: "
        "это неизвестность, которую нельзя достраивать за него."
    )


class Completeness(BaseModel):
    score: int = Field(ge=0, le=100)
    level: Literal["high", "medium", "low"]
    skipped: bool
    summary: str


class FinalContextPayload(BaseModel):
    """Итог Итерации 1: упакованный контекст, готовый к передаче дальше."""

    situation_framing: str = Field(description="Жёсткая сборка ситуации: домен, тип тупика, ставки, срок")
    domain: str
    domain_tags: list[str] = Field(default_factory=list)
    stuck_type: StuckType
    urgency: Urgency
    confirmed_constraints: list[ConstraintEntry] = Field(default_factory=list)
    verified_constraints: list[ConstraintEntry] = Field(
        default_factory=list,
        description=(
            "Жёсткая рамка реальности: 100%-факты из запроса, калибровки и профиля. "
            "В рой гипотез они не попадают и пересказу не подлежат."
        ),
    )
    self_reported_admissions: list[SelfReportedAdmission] = Field(
        default_factory=list,
        description="Что пользователь уже сам назвал: гипотезой-открытием это быть не может",
    )
    structural_anomalies: list[StructuralAnomaly] = Field(
        default_factory=list,
        description=(
            "ТОЛЬКО открытые структурные аномалии: после парадоксов закрытые сюда не попадают. "
            "Обязательная цель первого среза роя."
        ),
    )
    resolved_anomalies: list[ResolvedAnomaly] = Field(
        default_factory=list,
        max_length=6,
        description="Аномалии, объяснённые пользователем в парадоксах: установленные факты, не гипотезы",
    )
    synthesized_truths: list[str] = Field(
        default_factory=list,
        max_length=5,
        description=(
            "Вскрытые «Воронкой парадоксов» объяснения реальности. Это не гипотезы: "
            "они передаются в рой, досье и память как установленные объяснения."
        ),
    )
    profile_facts_in_play: list[ProfileFactInPlay] = Field(default_factory=list)
    linguistic_flags: list[LinguisticMarker] = Field(default_factory=list)
    contradictions_in_play: list[ProfileContradiction] = Field(default_factory=list)
    open_answers: list[OpenAnswerRead] = Field(default_factory=list)
    not_provided: list[NotProvidedField] = Field(
        default_factory=list,
        description="Пропущенные параметры и пустые открытые вопросы со статусом NOT_PROVIDED_BY_USER",
    )
    remaining_unknowns: list[str] = Field(default_factory=list)
    completeness: Completeness
    handoff_notes: list[str] = Field(default_factory=list, description="Что следующему этапу нельзя предполагать и что проверять первым")


# ─────────────────────────────────────────────────────────────────────────────
# Слой 3.5. Итерация 2 — рой гипотез (Агент 2) и зонды (Агент 3)
# ─────────────────────────────────────────────────────────────────────────────


class SwarmHypothesisDraft(BaseModel):
    """Гипотеза в том виде, в котором её возвращает Агент 2. Весов модель не считает."""

    model_config = ConfigDict(extra="ignore")

    slice: SwarmSlice

    @field_validator("slice", mode="before")
    @classmethod
    def _legacy_slice(cls, value: object) -> object:
        return safe_swarm_slice(value)

    @field_validator("title", "description", mode="before")
    @classmethod
    def _text_not_none(cls, value: object) -> str:
        return str(value or "")

    title: str = Field(
        default="",
        description=(
            "Причинно-следственная гипотеза 10–30 слов: [скрытый механизм] → [почему он блокирует выход]. "
            "Короткие заголовки генератор разворачивает по description."
        ),
    )
    description: str = Field(default="", description="Суть гипотезы, 1–2 предложения")
    initial_priority: int = Field(default=5, description="Стартовый приоритет: 10 — самая правдоподобная версия")

    @field_validator("initial_priority", mode="before")
    @classmethod
    def _clamp_priority(cls, value: object) -> int:
        try:
            number = int(float(str(value).strip()))
        except (TypeError, ValueError):
            return 5
        return max(1, min(10, number))
    profile_anchor: str | None = Field(
        default=None,
        description="На что опирается гипотеза в профиле: contradictions_and_defenses.C1 / blind_spots.B2",
    )


class SwarmHypothesis(BaseModel):
    """Гипотеза в состоянии роя.

    ``weight`` — это независимая уверенность фактора 0..1 (0–100%), а не доля массы:
    сумма по рою больше не нормируется к 1.0, поэтому гипотезы из разных срезов
    могут быть сильными одновременно.
    """

    id: str = Field(pattern=r"^H\d{2}$")
    slice: SwarmSlice

    @field_validator("slice", mode="before")
    @classmethod
    def _legacy_slice(cls, value: object) -> object:
        return safe_swarm_slice(value)

    title: str = Field(min_length=3, max_length=360)
    description: str
    weight: float = Field(ge=0.0, le=1.0)
    previous_weight: float = Field(ge=0.0, le=1.0)
    status: HypothesisStatus = "active"
    initial_priority: int = Field(default=5, ge=1, le=10)
    profile_anchor: str | None = None
    is_mutated: bool = Field(
        default=False,
        description="Гипотеза родилась из нового факта в ответе пользователя (мутация роя), а не из Агента 2",
    )


class ProbeOption(BaseModel):
    id: str = Field(default="", max_length=32)
    label: str = Field(default="", max_length=180)
    target_hypothesis_ids: list[str] = Field(default_factory=list)
    linked_hypothesis_ids: list[str] = Field(
        default_factory=list,
        description="Гипотезы, которые эта карточка представляет: выбор карточки подтверждает их, отказ — ослабляет",
    )


class Probe(BaseModel):
    """Один микро-зонд. 3–4 варианта ответа, открытых вопросов нет."""

    step: int = Field(ge=1, le=10)
    probe_type: ProbeType
    question: str = Field(default="", max_length=240)
    why_this_split: str = Field(default="", max_length=400)
    options: list[ProbeOption] = Field(default_factory=list, max_length=4)
    target_hypothesis_ids: list[str] = Field(default_factory=list)
    allow_free_text: bool = True

    @field_validator("options")
    @classmethod
    def _unique_options(cls, options: list[ProbeOption]) -> list[ProbeOption]:
        ids = [o.id for o in options]
        if len(ids) != len(set(ids)):
            raise ValueError("probe option ids must be unique")
        return options


class Agent2Output(BaseModel):
    """Контракт Агента 2: число гипотез — подсказка промпта, а не жёсткая квота."""

    model_config = ConfigDict(extra="ignore")

    @field_validator("swarm_note", mode="before")
    @classmethod
    def _note_not_none(cls, value: object) -> str:
        return str(value or "")

    swarm_note: str = Field(default="", description="Одна жёсткая строка о том, что показывает разложение")
    hypotheses: list[SwarmHypothesisDraft] = Field(default_factory=list)


class Agent3ProbeOutput(BaseModel):
    """Контракт Агента 3 в режиме генерации зонда."""

    model_config = ConfigDict(extra="ignore")

    @field_validator("probe_type", mode="before")
    @classmethod
    def _safe_probe_type(cls, value: object) -> str:
        raw = str(value or "").strip()
        return raw if raw in {"provocation_cards", "direct_fork"} else "provocation_cards"

    probe_type: Agent3ProbeType
    question: str = Field(default="", max_length=240)
    why_this_split: str = Field(default="", max_length=400)
    target_hypothesis_ids: list[str] = Field(default_factory=list)
    options: list[ProbeOption] = Field(default_factory=list, max_length=8)


class VerdictEntry(BaseModel):
    """Дискретный вердикт Агента 3 по одной гипотезе. Дроби считает только бэкенд."""

    model_config = ConfigDict(extra="ignore")

    hypothesis_id: str = Field(default="", max_length=40)
    verdict: Verdict
    note: str | None = Field(default=None, max_length=240)


class Agent3VerdictsOutput(BaseModel):
    """Контракт Агента 3 в режиме оценки ответа пользователя."""

    model_config = ConfigDict(extra="ignore")

    read: str = Field(default="", max_length=600, description="Что ответ говорит о ситуации, одной жёсткой фразой")
    verdicts: list[VerdictEntry] = Field(default_factory=list, max_length=40)
    mutated_hypotheses: list[MutatedHypothesisDraft] = Field(
        default_factory=list,
        max_length=2,
        description="0–2 новые гипотезы под существенно новый эмпирический факт из свободного ответа",
    )
    next_focus: str | None = Field(default=None, max_length=240)


class MutatedHypothesisDraft(BaseModel):
    """Новая гипотеза, рождённая новым фактом в свободном ответе (мутация роя Агентом 3)."""

    model_config = ConfigDict(extra="ignore")

    slice: SwarmSlice

    @field_validator("slice", mode="before")
    @classmethod
    def _legacy_slice(cls, value: object) -> object:
        return safe_swarm_slice(value)

    @field_validator("title", "description", mode="before")
    @classmethod
    def _text_not_none(cls, value: object) -> str:
        return str(value or "")

    title: str = Field(
        default="",
        description="10–30 слов: скрытый механизм → почему он удерживает тупик",
    )
    description: str = Field(default="", description="Что объясняет новый факт, 1–2 предложения")
    replaces_hypothesis_id: str | None = Field(
        default=None,
        description="Неактуальная гипотеза, вместо которой родилась эта (необязательно)",
    )

    @field_validator("replaces_hypothesis_id", mode="before")
    @classmethod
    def _safe_replaces_id(cls, value: object) -> str | None:
        raw = str(value or "").strip().upper()
        return raw if re.fullmatch(r"H\d{2}", raw) else None


class ProbeAnswer(BaseModel):
    option_ids: list[str] = Field(default_factory=list, max_length=4)
    free_text: str = Field(default="", max_length=400)
    nothing_fits: bool = False

    @field_validator("free_text")
    @classmethod
    def _strip(cls, value: str) -> str:
        return value.strip()


class WeightUpdate(BaseModel):
    """Результат детерминированного пересчёта по одной гипотезе."""

    hypothesis_id: str
    verdict: Verdict
    multiplier: float
    weight_before: float
    weight_after: float
    eliminated: bool = False


class MissRecoveryOutput(BaseModel):
    """Контракт восстановления после «всё мимо»: 2–4 свежие гипотезы, не повторяющие отброшенный контур."""

    model_config = ConfigDict(extra="ignore")

    read: str = Field(default="", max_length=600, description="Что стало ясно из пояснения пользователя")
    hypotheses: list[MutatedHypothesisDraft] = Field(
        default_factory=list,
        max_length=8,
        description="Свежие версии следующего уровня, а не пересказ уже отброшенных карточек",
    )
    next_focus: str | None = Field(default=None, max_length=240)


class ProbeStep(BaseModel):
    """Шаг зондирования: что спросили, что ответили, что это дало весам."""

    step: int
    probe: Probe
    answer: ProbeAnswer
    read: str
    weight_updates: list[WeightUpdate] = Field(default_factory=list)
    mutated_ids: list[str] = Field(
        default_factory=list,
        description="Гипотезы, добавленные мутацией роя на этом шаге",
    )
    model_miss: bool = Field(
        default=False,
        description="Пользователь нажал «всё мимо»: это промах карточек модели, а не сопротивление",
    )
    recovery: Literal["none", "clarify", "mutation"] = Field(
        default="none",
        description="Что сделал бэкенд после промаха: уточнение, мутация роя или ничего",
    )
    at: datetime = Field(default_factory=utc_now)


class DiagnosisSummary(BaseModel):
    status: StopStatus
    winner_ids: list[str] = Field(default_factory=list)
    reason: str
    probes_used: int
    active_left: int
    finished_at: datetime = Field(default_factory=utc_now)


# ─────────────────────────────────────────────────────────────────────────────
# Слой 4. Файл сессии
# ─────────────────────────────────────────────────────────────────────────────


class LLMSettings(BaseModel):
    """Настройки вызова, которые фронтенд присылает вместе с запросом.

    Приоритет ключа: ``api_key`` из localStorage браузера (приходит в запросе) →
    env-ключ сервера (Vercel), если пришла пустая строка. Ключ НЕ сохраняется
    ни в сессии, ни в логах: он передаётся только на время вызова LLM.
    """

    model_config = ConfigDict(extra="forbid")

    provider: str = Field(default="hydra", max_length=40)
    model: str = Field(default="", max_length=120)
    api_key: str = Field(default="", max_length=4096, repr=False)


class LLMRunInfo(BaseModel):
    mode: Literal["mock", "live"]
    provider: str | None = None
    model: str
    latency_ms: int
    attempts: int = 1
    response_format: str | None = Field(default=None, description="какой формат ответа принял провайдер")
    request_id: str | None = None


class SessionEvent(BaseModel):
    at: datetime = Field(default_factory=utc_now)
    step: str
    note: str


# ─────────────────────────────────────────────────────────────────────────────
# Слой 2.5. Воронка парадоксов (3×5 → 2×4 → 1×3)
# ─────────────────────────────────────────────────────────────────────────────

ParadoxFunnelStatus = Literal["pending", "round_1", "round_2", "round_3", "completed", "skipped"]
PARADOX_ROUND_TITLES: dict[int, str] = {
    1: "Карта аномалий",
    2: "Расщепление узлов",
    3: "Корневой нерв",
}
PARADOX_ROUND_SIZES: dict[int, tuple[int, int]] = {1: (3, 5), 2: (2, 4), 3: (1, 3)}


class ParadoxItem(BaseModel):
    """Один парадокс раунда: вопрос, конкретные жизненные механизмы и ответ пользователя."""

    model_config = ConfigDict(extra="ignore")

    id: str = Field(min_length=1, max_length=60)
    title: str = Field(default="", max_length=120)
    question: str = Field(default="", max_length=400)
    options: list[str] = Field(default_factory=list, max_length=5)
    selected_options: list[str] = Field(default_factory=list, max_length=5)
    free_text: str | None = Field(default=None, max_length=800)
    # Чекбокс — огрублённый выбор из готовых механизмов, свободный текст — дословный факт.
    selected_signal_source: SignalSource = "APPROXIMATE_UI_CHIP"
    free_text_signal_source: SignalSource = "VERBATIM_USER_FACT"


class ParadoxRound(BaseModel):
    round_number: Literal[1, 2, 3]
    title: str = Field(min_length=3, max_length=80)
    paradoxes: list[ParadoxItem] = Field(default_factory=list, max_length=3)


class ParadoxFunnel(BaseModel):
    """Состояние обязательного этапа между калибровкой и роем гипотез."""

    status: ParadoxFunnelStatus = "pending"
    current_round: Literal[1, 2, 3] = 1
    rounds: list[ParadoxRound] = Field(default_factory=list, max_length=3)
    synthesized_truths: list[str] = Field(default_factory=list, max_length=5)
    resolved_anomalies: list[ResolvedAnomaly] = Field(
        default_factory=list,
        max_length=6,
        description="Лежит и в контексте, и в воронке: итоговый экран показывает закрытые аномалии",
    )


class ParadoxDraft(BaseModel):
    """Парадокс от модели: без ответов пользователя, только вопрос и механизмы."""

    model_config = ConfigDict(extra="ignore")

    id: str = Field(default="", max_length=60)
    title: str = Field(default="", max_length=120)
    question: str = Field(default="", max_length=400)
    options: list[str] = Field(default_factory=list, max_length=8)


class ParadoxRoundDraft(BaseModel):
    model_config = ConfigDict(extra="ignore")

    round_number: Literal[1, 2, 3]
    paradoxes: list[ParadoxDraft] = Field(default_factory=list, max_length=5)


class ParadoxFactDraft(BaseModel):
    """Новый твёрдый факт, который пользователь сообщил свободным текстом в парадоксах."""

    model_config = ConfigDict(extra="ignore")

    parameter: str = Field(default="", max_length=80)
    answer: str = Field(default="", max_length=400)


class ParadoxResolutionDraft(BaseModel):
    """Модель закрывает конкретную аномалию вскрытым фактом; текст аномалии берём из контекста."""

    model_config = ConfigDict(extra="ignore")

    anomaly_id: str = Field(min_length=2, max_length=40, description="id из structural_anomalies")
    resolved_fact: str = Field(default="", max_length=500)


class ParadoxSynthesisDraft(BaseModel):
    model_config = ConfigDict(extra="ignore")

    synthesized_truths: list[str] = Field(default_factory=list, max_length=8)
    new_verified_constraints: list[ParadoxFactDraft] = Field(default_factory=list, max_length=8)
    resolved_anomalies: list[ParadoxResolutionDraft] = Field(default_factory=list, max_length=10)
    new_open_anomalies: list[StructuralAnomaly] = Field(default_factory=list, max_length=3)


class ParadoxSynthesisResult(BaseModel):
    """Санитизированный синтез: модель отдала намерения, бэкенд — проверенные id и факты."""

    synthesized_truths: list[str] = Field(default_factory=list, max_length=5)
    new_verified_constraints: list[ParadoxFactDraft] = Field(default_factory=list, max_length=4)
    resolved_anomalies: list[ResolvedAnomaly] = Field(default_factory=list, max_length=6)
    new_open_anomalies: list[StructuralAnomaly] = Field(default_factory=list, max_length=3)


# ─────────────────────────────────────────────────────────────────────────────
# Шаг 2/3. Solution Space & Trade-offs: маршруты между роем и досье
# ─────────────────────────────────────────────────────────────────────────────

RouteId = Literal["R1", "R2", "R3"]
RouteFeasibility = Literal["viable_now", "requires_blocker_zero", "high_tail_risk"]
StrategySpaceStatus = Literal["pending", "ready", "selected"]


class StrategyRoute(BaseModel):
    """Один принципиально отличающийся маршрут решения, а не вариант одной тактики."""

    model_config = ConfigDict(extra="ignore")

    id: str = Field(default="", max_length=8)
    title: str = Field(default="", max_length=240)
    core_mechanism: str = Field(default="", max_length=1200)
    what_it_buys: str = Field(default="", max_length=600)
    honest_cost_and_risks: str = Field(default="", max_length=1200)
    feasibility_verdict: RouteFeasibility = "viable_now"
    first_condition: str = Field(default="", max_length=600)


class StrategyArchitectOutput(BaseModel):
    """Сырой выход Strategy_Architect: бэкенд проверяет и нормализует его перед сохранением."""

    model_config = ConfigDict(extra="ignore")

    hard_constraints_summary: list[str] = Field(default_factory=list, max_length=6)
    routes: list[StrategyRoute] = Field(default_factory=list, max_length=6)


class StrategySpace(BaseModel):
    """Пространство решений сессии: жёсткие ограничения, маршруты и выбор пользователя."""

    model_config = ConfigDict(extra="ignore")

    status: StrategySpaceStatus = "pending"
    hard_constraints_summary: list[str] = Field(default_factory=list, max_length=6)
    routes: list[StrategyRoute] = Field(default_factory=list, max_length=8)
    selected_route_id: RouteId | None = None
    user_route_note: str | None = Field(default=None, max_length=1200)

    def route(self, route_id: str) -> StrategyRoute | None:
        return next((route for route in self.routes if route.id == route_id), None)


class ParadoxAnswerInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    paradox_id: str = Field(min_length=2, max_length=60)
    selected_options: list[str] = Field(default_factory=list, max_length=5)
    free_text: str = Field(default="", max_length=800)

    @field_validator("free_text")
    @classmethod
    def _strip_paradox_text(cls, value: str) -> str:
        return value.strip()


class ParadoxInitRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    profile: ProfileView
    llm: LLMSettings | None = None
    session_snapshot: "SessionFile | None" = None


class ParadoxSubmitRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    profile: ProfileView
    answers: list[ParadoxAnswerInput] = Field(default_factory=list, max_length=3)
    skip_remaining: bool = False
    llm: LLMSettings | None = None
    session_snapshot: "SessionFile | None" = None


class ParadoxResponse(BaseModel):
    session_id: str
    stage: str
    session: "SessionFile | None" = None
    funnel: ParadoxFunnel
    round: ParadoxRound | None = None
    completed: bool = False
    skipped: bool = False
    llm: list[LLMRunInfo] = Field(default_factory=list)


class SessionFile(BaseModel):
    schema_version: str = SCHEMA_VERSION
    session_id: str
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)
    stage: Literal[
        "initial_analysis",
        "awaiting_calibration",
        "context_collected",
        "paradox_in_progress",
        "paradox_ready",
        "swarm_ready",
        "probing",
        "diagnosed",
        "routes_ready",
        "routes_selected",
        "dossier_ready",
        "memory_synced",
    ] = "initial_analysis"
    raw_query: str
    llm: LLMRunInfo | None = None
    initial_extraction: InitialExtraction | None = None
    calibration_schema: CalibrationSchema | None = None
    calibration_answers: CalibrationAnswers | None = None
    final_context_payload: FinalContextPayload | None = None
    # ── Этап парадоксов ──
    paradox_funnel: ParadoxFunnel | None = None
    # ── Итерация 2 ──
    hypotheses_count: HypothesesCount | None = None
    hypotheses_swarm: list[SwarmHypothesis] = Field(default_factory=list)
    current_probe: Probe | None = None
    probes_history: list[ProbeStep] = Field(default_factory=list)
    diagnosis_summary: DiagnosisSummary | None = None
    # ── Шаг 2/3: пространство решений ──
    strategy_space: StrategySpace | None = None
    # ── Итерация 3 ──
    dossier: "Dossier | None" = None
    # ── Итерация 4 ──
    memory_consolidation: "MemoryConsolidation | None" = None
    # Режим памяти фиксируется на старте сессии. Продуктовый режим — личный профиль (fresh).
    profile_mode: ProfileMode = "fresh"
    events: list[SessionEvent] = Field(default_factory=list)


# ─────────────────────────────────────────────────────────────────────────────
# Слой 5. HTTP-контракты API
# ─────────────────────────────────────────────────────────────────────────────


class StartSessionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    query: str = Field(min_length=8, max_length=4000, description="Короткий запрос пользователя, 1–3 предложения")
    # Память живёт только в localStorage браузера: сервер получает её с каждым запросом.
    profile: ProfileView
    llm: LLMSettings | None = Field(
        default=None,
        description="Провайдер/модель/ключ из настроек браузера. В mock-режиме игнорируется.",
    )

    @field_validator("query")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        cleaned = value.strip()
        if len(cleaned) < 8:
            raise ValueError("query is too short — опиши ситуацию хотя бы одной фразой")
        return cleaned


class SessionSnapshot(BaseModel):
    """Копия состояния сессии, которую клиент уже получил от /start.

    Сервер stateless: снимок приходит с каждым запросом, поэтому шаг восстанавливается
    даже после холодного старта serverless-функции.
    """

    model_config = ConfigDict(extra="forbid")
    raw_query: str = Field(min_length=1, max_length=4000)
    initial_extraction: InitialExtraction
    calibration_schema: CalibrationSchema
    llm: LLMRunInfo | None = None
    # режим памяти фиксируется вместе со снимком, чтобы холодный инстанс не потерял профиль
    profile_mode: ProfileMode = "fresh"


class CalibrateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    profile: ProfileView
    selected_chips: dict[str, list[str]] = Field(default_factory=dict)
    optional_answers: dict[str, str] = Field(default_factory=dict)
    skipped: bool = False
    session_snapshot: SessionSnapshot | None = None

    @field_validator("optional_answers")
    @classmethod
    def _strip_answers(cls, value: dict[str, str]) -> dict[str, str]:
        return {k: v.strip() for k, v in value.items() if v and v.strip()}


class ProfileSummary(BaseModel):
    user_id: str
    traits_count: int
    current_facts_count: int
    stale_facts_count: int
    blind_spots_count: int
    assets_count: int = 0
    updated_at: datetime | None = None


class StartSessionResponse(BaseModel):
    session_id: str
    created_at: datetime
    stage: str
    session: "SessionFile | None" = None
    raw_query: str
    initial_extraction: InitialExtraction
    calibration_schema: CalibrationSchema
    profile_summary: ProfileSummary
    profile_mode: ProfileMode = "fresh"
    llm: LLMRunInfo


# ─────────────────────────────────────────────────────────────────────────────
# Слой 5.5. HTTP-контракты Итерации 2
# ─────────────────────────────────────────────────────────────────────────────


class SwarmInitRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    profile: ProfileView
    hypotheses_count: HypothesesCount | None = Field(default=None, description="6 | 12 | 18; по умолчанию из настроек")
    llm: LLMSettings | None = None
    session_snapshot: "SessionFile | None" = Field(
        default=None,
        description="Полное состояние сессии с клиента: сервер не хранит её у себя",
    )


class SwarmInitResponse(BaseModel):
    session_id: str
    stage: str
    session: SessionFile | None = None
    hypotheses_count: HypothesesCount
    hypotheses_swarm: list[SwarmHypothesis]
    probe: Probe
    probes_used: int
    max_probes: int
    min_probes: int
    llm: list[LLMRunInfo] = Field(default_factory=list)


class ProbeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    profile: ProfileView
    option_ids: list[str] = Field(default_factory=list, max_length=4)
    free_text: str = Field(default="", max_length=400)
    nothing_fits: bool = False
    llm: LLMSettings | None = None
    session_snapshot: "SessionFile | None" = None

    @field_validator("free_text")
    @classmethod
    def _strip_free_text(cls, value: str) -> str:
        return value.strip()


class ProbeResponse(BaseModel):
    session_id: str
    stage: str
    session: SessionFile | None = None
    hypotheses_count: HypothesesCount
    hypotheses_swarm: list[SwarmHypothesis]
    applied: ProbeStep
    next_probe: Probe | None = None
    diagnosis_summary: DiagnosisSummary | None = None
    probes_used: int
    max_probes: int
    min_probes: int
    llm: list[LLMRunInfo] = Field(default_factory=list)


# ─────────────────────────────────────────────────────────────────────────────
# Слой 4. Итерация 3: стратегическое досье Агента 4 (Tough_Strategist)
# ─────────────────────────────────────────────────────────────────────────────


class DossierInteraction(BaseModel):
    """Дочернее уточнение по блоку: углубление или разбор возражения."""

    type: DossierInteractionType
    user_note: str | None = Field(default=None, max_length=1200)
    strategist_reply: str = Field(description="Ответ стратега: markdown, без воды")
    updated_content: str | None = Field(
        default=None, description="Новая редакция блока, если стратег признал промах модели"
    )
    mode: CrossExamMode | None = Field(default=None, description="Вердикт кросс-экзамена, только для challenge")
    timestamp: datetime = Field(default_factory=utc_now)


class DossierBlock(BaseModel):
    """Один смысловой блок досье с реакцией пользователя и тредом уточнений."""

    id: DossierBlockId
    title: str = Field(default="", max_length=120)
    content: str = Field(default="", max_length=6000)
    evidence_refs: list[str] = Field(default_factory=list, max_length=8)
    feedback: DossierFeedback | None = None
    interactions: list[DossierInteraction] = Field(default_factory=list)


class Dossier(BaseModel):
    """Досье сессии: ровно пять блоков в фиксированном порядке."""

    status: DossierStatus = "pending"
    generated_at: datetime | None = None
    strategist_note: str = Field(default="", max_length=400)
    blocks: list[DossierBlock] = Field(default_factory=list)

    def block(self, block_id: str) -> DossierBlock:
        for item in self.blocks:
            if item.id == block_id:
                return item
        raise KeyError(block_id)


class Agent4Block(BaseModel):
    """Блок в том виде, в котором его возвращает LLM.

    ``id`` не ограничен enum: лишний/неизвестный блок генератор просто игнорирует,
    а не отправляет весь ответ на ремонт-ретрай.
    """

    model_config = ConfigDict(extra="ignore")

    id: str = Field(default="", max_length=60)
    title: str = Field(default="", max_length=120, description="Жёсткий заголовок блока")
    content: str = Field(
        default="",
        max_length=4000,
        description="Markdown: абзацы, короткие списки, **акценты**. Без общих советов.",
    )
    evidence_refs: list[str] = Field(
        default_factory=list,
        max_length=16,
        description=(
            "Короткие человеческие ярлыки на русском: «Фактор: нет даты решения», «Обязательства: ипотека 41 000 ₽», "
            "«Зонд 4: воронка 30/15/3», «Обстоятельство: мать требует помощи». Технические ключи запрещены."
        ),
    )


class Agent4DossierOutput(BaseModel):
    """Контракт Агента 4 в режиме синтеза досье: набор блоков нормализует генератор."""

    model_config = ConfigDict(extra="ignore")

    strategist_note: str = Field(default="", max_length=300, description="Одна жёсткая строка о том, что видно в целом")
    blocks: list[Agent4Block] = Field(default_factory=list)


class Agent4DeepDiveOutput(BaseModel):
    """Контракт Агента 4 в режиме углубления одного блока."""

    model_config = ConfigDict(extra="ignore")

    strategist_reply: str = Field(
        default="",
        max_length=4000,
        description="Углублённый разбор: механика, сценарий провала/выхода, острый проверочный вопрос",
    )
    updated_content: str | None = Field(default=None, max_length=4000)


class Agent4CrossExamOutput(BaseModel):
    """Контракт Агента 4 в режиме разбора возражения (Cross-Examination)."""

    model_config = ConfigDict(extra="ignore")

    verdict: CrossExamMode
    strategist_reply: str = Field(default="", max_length=4000)
    updated_content: str | None = Field(
        default=None,
        description="Новая редакция блока — обязательна при verdict=model_miss, иначе null",
    )


# ─────────────────────────────────────────────────────────────────────────────
# Слой 5.6. HTTP-контракты Итерации 3
# ─────────────────────────────────────────────────────────────────────────────


class RoutesGenerateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    profile: ProfileView
    llm: LLMSettings | None = None
    session_snapshot: "SessionFile | None" = None


class RoutesSelectRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    profile: ProfileView
    route_id: RouteId
    user_note: str | None = Field(default=None, max_length=1200)
    llm: LLMSettings | None = None
    session_snapshot: "SessionFile | None" = None

    @field_validator("user_note")
    @classmethod
    def _strip_route_note(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None


class RoutesResponse(BaseModel):
    session_id: str
    stage: str
    session: SessionFile | None = None
    strategy_space: StrategySpace
    cached: bool = False
    llm: list[LLMRunInfo] = Field(default_factory=list)


class DossierGenerateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    profile: ProfileView
    llm: LLMSettings | None = None
    session_snapshot: "SessionFile | None" = Field(
        default=None,
        description="Полное состояние сессии с клиента: сервер не хранит её у себя",
    )


class DossierReactRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    profile: ProfileView
    action: DossierAction
    user_note: str | None = Field(default=None, max_length=1200)
    llm: LLMSettings | None = None
    session_snapshot: "SessionFile | None" = None

    @field_validator("user_note")
    @classmethod
    def _strip_note(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None


class DossierResponse(BaseModel):
    session_id: str
    stage: str
    session: SessionFile | None = None
    dossier: Dossier
    block: DossierBlock | None = Field(default=None, description="Блок, к которому было применено действие")
    interaction: DossierInteraction | None = Field(default=None, description="Новое уточнение, если оно было")
    cached: bool = Field(default=False, description="Досье уже было собрано — LLM повторно не вызывалась")
    llm: list[LLMRunInfo] = Field(default_factory=list)


# ─────────────────────────────────────────────────────────────────────────────
# Слой 5.7. Агент 5 (Memory_Consolidator): patch-движок памяти (Итерация 4)
# ─────────────────────────────────────────────────────────────────────────────

MemoryLayer = Literal[
    "traits_and_cognitive",
    "life_nuances",
    "contradictions_and_defenses",
    "blind_spots",
    "assets_and_superpowers",
]

# Бейджи для виджета «Синхронизация с памятью»: фронтенд раскрашивает по ним.
ChangeKind = Literal[
    "added",
    "reinforced",
    "weakened",
    "updated",
    "refreshed",
    "archived",
    "removed",
    "resolved",
    "confirmed",
    "rejected",
]


class TraitOp(BaseModel):
    """Дискретная команда по черте. Float-уверенность считает бэкенд, а не модель."""

    model_config = ConfigDict(extra="ignore")

    op: Literal["add", "reinforce", "weaken"]
    item_id: str | None = Field(default=None, description="id существующей черты для reinforce/weaken")
    label: str | None = Field(default=None, max_length=200)
    reason: str = Field(default="", max_length=400)

    @model_validator(mode="after")
    def _check(self) -> "TraitOp":
        if self.op == "add" and not (self.label or "").strip():
            raise ValueError("trait_op add требует label")
        if self.op in ("reinforce", "weaken") and not (self.item_id or "").strip():
            raise ValueError(f"trait_op {self.op} требует item_id")
        return self


class NuanceOp(BaseModel):
    """Команда по жизненному нюансу. TTL и вес выставляет код по категории."""

    model_config = ConfigDict(extra="ignore")

    op: Literal["add", "update_fact", "refresh_ttl", "archive", "remove"]
    item_id: str | None = None
    category: LifeCategory | None = None
    fact: str | None = Field(default=None, max_length=400)
    impact_weight: ImpactWeight | None = None
    expires_at: datetime | None = Field(default=None, description="Ручное переопределение TTL, обычно null")
    reason: str = Field(default="", max_length=400)

    @model_validator(mode="after")
    def _check(self) -> "NuanceOp":
        if self.op == "add":
            if not self.category or not (self.fact or "").strip():
                raise ValueError("nuance_op add требует category и fact")
        if self.op == "update_fact":
            if not (self.item_id or "").strip():
                raise ValueError("nuance_op update_fact требует item_id")
            if not (self.fact or "").strip() and self.category is None and self.expires_at is None:
                raise ValueError("nuance_op update_fact требует fact, category или expires_at")
        if self.op in ("refresh_ttl", "archive", "remove") and not (self.item_id or "").strip():
            raise ValueError(f"nuance_op {self.op} требует item_id")
        return self


class ContradictionOp(BaseModel):
    """Команда по противоречию. ``resistance_level`` модель не задаёт: уровень считает бэкенд
    по фактам сессии, поэтому лишнее поле из ответа LLM просто игнорируется (extra="ignore")."""

    model_config = ConfigDict(extra="ignore")

    op: Literal["add", "reinforce", "resolve"]
    item_id: str | None = None
    declared: str | None = Field(default=None, max_length=400)
    observed_pattern: str | None = Field(default=None, max_length=600)
    defense_mechanism: str | None = Field(default=None, max_length=400)
    reason: str = Field(default="", max_length=400)

    @model_validator(mode="after")
    def _check(self) -> "ContradictionOp":
        if self.op == "add" and not (
            (self.declared or "").strip()
            and (self.observed_pattern or "").strip()
            and (self.defense_mechanism or "").strip()
        ):
            raise ValueError("contradiction_op add требует declared, observed_pattern и defense_mechanism")
        if self.op != "add" and not (self.item_id or "").strip():
            raise ValueError(f"contradiction_op {self.op} требует item_id")
        return self


class BlindSpotOp(BaseModel):
    model_config = ConfigDict(extra="ignore")

    op: Literal["add", "promote_to_confirmed", "reject"]
    item_id: str | None = None
    domain: str | None = Field(default=None, max_length=120)
    hypothesis: str | None = Field(default=None, max_length=600)
    reason: str = Field(default="", max_length=400)

    @model_validator(mode="after")
    def _check(self) -> "BlindSpotOp":
        if self.op == "add" and not ((self.domain or "").strip() and (self.hypothesis or "").strip()):
            raise ValueError("blind_spot_op add требует domain и hypothesis")
        if self.op != "add" and not (self.item_id or "").strip():
            raise ValueError(f"blind_spot_op {self.op} требует item_id")
        return self


class AssetOp(BaseModel):
    """Дискретная команда по активу. Уверенность считает бэкенд, а не модель.

    ``add`` — новый доказанный актив (0.65). ``reinforce`` — новое доказательство уже
    известного актива (рост по формуле). ``update`` — уточнение формулировки без
    пересчёта уверенности. ``archive`` — актив больше не актуален.
    """

    model_config = ConfigDict(extra="ignore")

    op: Literal["add", "reinforce", "update", "archive"]
    item_id: str | None = Field(default=None, description="id существующего актива для reinforce/update/archive")
    category: AssetCategory | None = None
    asset: str | None = Field(default=None, max_length=500)
    leverage_potential: str | None = Field(default=None, max_length=800)
    evidence: str | None = Field(default=None, max_length=800)
    reason: str = Field(default="", max_length=400)

    @model_validator(mode="after")
    def _check(self) -> "AssetOp":
        if self.op == "add":
            missing = [
                name
                for name, value in (
                    ("category", self.category),
                    ("asset", self.asset),
                    ("leverage_potential", self.leverage_potential),
                    ("evidence", self.evidence),
                )
                if value is None or (isinstance(value, str) and not value.strip())
            ]
            if missing:
                raise ValueError(f"asset_op add требует {', '.join(sorted(set(missing)))}")
        if self.op != "add" and not (self.item_id or "").strip():
            raise ValueError(f"asset_op {self.op} требует item_id")
        if self.op == "update" and not any(
            value is not None
            for value in (self.category, self.asset, self.leverage_potential, self.evidence)
        ):
            raise ValueError("asset_op update требует хотя бы одно поле для изменения")
        return self


class MemoryPatch(BaseModel):
    """То, что возвращает Агент 5: только операции, никогда не весь профиль."""

    model_config = ConfigDict(extra="ignore")

    trait_ops: list[TraitOp] = Field(default_factory=list)
    nuance_ops: list[NuanceOp] = Field(default_factory=list)
    contradiction_ops: list[ContradictionOp] = Field(default_factory=list)
    blind_spot_ops: list[BlindSpotOp] = Field(default_factory=list)
    asset_ops: list[AssetOp] = Field(default_factory=list)
    learnings_summary: list[str] = Field(default_factory=list)

    @field_validator("learnings_summary")
    @classmethod
    def _clean_summary(cls, value: list[str]) -> list[str]:
        cleaned: list[str] = []
        for item in value:
            text = " ".join(str(item).split()).strip(" -•")
            if text and len(text) > 3 and text not in cleaned:
                cleaned.append(text[:240])
        return cleaned[:4]

    def operations_count(self) -> int:
        return (
            len(self.trait_ops)
            + len(self.nuance_ops)
            + len(self.contradiction_ops)
            + len(self.blind_spot_ops)
            + len(self.asset_ops)
        )


class AppliedChange(BaseModel):
    """Человекочитаемая строка «что изменилось» для виджета Memory Diff."""

    layer: MemoryLayer
    op: str
    item_id: str
    kind: ChangeKind
    text: str


class MemoryConsolidation(BaseModel):
    """След консолидации в файле сессии: за счёт него повторный вызов не накручивает evidence_count."""

    status: Literal["applied", "cached", "failed"] = "applied"
    snapshot_before: UserProfile | None = Field(
        default=None,
        description="Слои профиля до первого применения патча этой сессии — база для пересчёта",
    )
    last_applied_patch: MemoryPatch | None = None
    created_items: list[str] = Field(
        default_factory=list,
        description="Записи, созданные патчем этой сессии: при пересборке базы они откатываются",
    )
    applied_diff: list[AppliedChange] = Field(default_factory=list)
    learnings_summary: list[str] = Field(default_factory=list)
    synced_interactions_count: int = 0
    timestamp: datetime = Field(default_factory=utc_now)
    note: str | None = None


class MemoryConsolidateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    profile: ProfileView
    force: bool = Field(default=False, description="Пересчитать патч, даже если новых реакций нет")
    llm: LLMSettings | None = None
    session_snapshot: "SessionFile | None" = None


class MemoryConsolidateResponse(BaseModel):
    session_id: str
    stage: str
    session: SessionFile | None = None
    consolidation: MemoryConsolidation
    profile: ProfileView
    llm: list[LLMRunInfo] = Field(default_factory=list)


# ────────────────────────── CRUD «Памяти» ──────────────────────────


class NuanceCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    profile: ProfileView
    category: LifeCategory
    fact: str = Field(min_length=4, max_length=400)
    impact_weight: ImpactWeight = "medium"
    expires_at: datetime | None = Field(default=None, description="Если null — считаем по категории или бессрочно")
    ttl_days: int | None = Field(default=None, ge=1, le=3650)
    verified_by_user: bool = True


class AssetCreateRequest(BaseModel):
    """Ручное добавление актива из «Памяти»: источник сразу user_edited."""

    model_config = ConfigDict(extra="forbid")

    profile: ProfileView
    category: AssetCategory
    asset: str = Field(min_length=4, max_length=500)
    leverage_potential: str = Field(default="", max_length=800)
    evidence: str = Field(default="", max_length=800)
    confidence: float = Field(default=0.8, ge=0.0, le=1.0)


class ProfileItemPatch(BaseModel):
    """Одно универсальное тело PATCH: допустимые поля проверяет сервис по слою."""

    model_config = ConfigDict(extra="forbid")

    profile: ProfileView
    label: str | None = Field(default=None, max_length=200)
    fact: str | None = Field(default=None, max_length=400)
    hypothesis: str | None = Field(default=None, max_length=600)
    domain: str | None = Field(default=None, max_length=120)
    declared: str | None = Field(default=None, max_length=400)
    observed_pattern: str | None = Field(default=None, max_length=600)
    defense_mechanism: str | None = Field(default=None, max_length=400)
    category: LifeCategory | None = None
    asset_category: AssetCategory | None = None
    asset: str | None = Field(default=None, max_length=500)
    leverage_potential: str | None = Field(default=None, max_length=800)
    evidence: str | None = Field(default=None, max_length=800)
    impact_weight: ImpactWeight | None = None
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    resistance_level: float | None = Field(default=None, ge=0.0, le=1.0)
    status: str | None = Field(default=None, max_length=40)
    expires_at: datetime | None = None
    ttl_days: int | None = Field(default=None, ge=1, le=3650)
    extend_ttl: bool = Field(default=False, description="«Подтвердить актуальность»: продлить TTL от сегодня")
    verified_by_user: bool | None = None

    def changed_fields(self) -> dict:
        return self.model_dump(exclude_unset=True, exclude_none=True, exclude={"profile"})


class ProfileStateRequest(BaseModel):
    """Тело stateless-запросов «Памяти»: профиль приходит из localStorage пользователя."""

    model_config = ConfigDict(extra="forbid")

    profile: ProfileView


class ProfileItemResponse(BaseModel):
    profile: ProfileView
    item_id: str | None = None
    layer: MemoryLayer | None = None
    message: str | None = None



# Forward refs на SessionFile в ответах, объявленных выше самого SessionFile.
for _model in (
    ParadoxResponse,
    StartSessionResponse,
    SwarmInitResponse,
    ProbeResponse,
    RoutesResponse,
    DossierResponse,
    MemoryConsolidateResponse,
):
    _model.model_rebuild()
