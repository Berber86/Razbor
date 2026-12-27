"""Оркестрация Итерации 4: консолидация памяти и ручное редактирование профиля.

Правила:
  * патч применяет только код (``profile_engine``), модель возвращает дискретные команды;
  * повторная консолидация той же сессии не накручивает ``evidence_count``: база откатывается
    к снимку «до патча», поверх остаются ручные правки и результаты других сессий;
  * все реакции сессии остаются в её файле, история изменений профиля видна в ответе.
"""

from __future__ import annotations

import re

from .. import store
from ..schemas import (
    AssetAndSuperpower,
    AssetCreateRequest,
    LifeNuance,
    LifeNuanceView,
    LLMRunInfo,
    LLMSettings,
    MemoryConsolidation,
    MemoryPatch,
    NuanceCreateRequest,
    ProfileItemPatch,
    ProfileView,
    SessionFile,
    UserProfile,
    utc_now,
)
from . import memory_consolidator, profile_engine, risk_boundary


class MemoryNotReady(RuntimeError):
    """Досье ещё не собрано: консолидировать нечего."""


class ProfileItemNotFound(RuntimeError):
    """В профиле нет записи с таким id в этом слое."""


PROFILE_LAYERS = (
    "traits_and_cognitive",
    "life_nuances",
    "contradictions_and_defenses",
    "blind_spots",
    "assets_and_superpowers",
)

# ── детерминированные фильтры памяти: модель предлагает, код проверяет ──

# Предметная лексика кейса: в устойчивых чертах её быть не может.
CASE_LEXICON = (
    "найм",
    "наём",
    "оффер",
    "продукт",
    "проект",
    "клиент",
    "партн",
    "зарплат",
    "вилк",
    "резюме",
    "собес",
    "реклам",
    "стартап",
    "компан",
)

# Утверждение отсутствия ресурса — самый частый фантом из пропущенной калибровки.
ABSENCE_RE = re.compile(
    r"(?:\bнет\b|\bнету\b|\bноль\b|\bнулев\w*|отсутств\w*)\s+(?:\w+\s+){0,2}?"
    r"(?P<noun1>денег|деньги|подушк\w*|запас\w*|резерв\w*|ресурс\w*|доход\w*|срок\w*)"
    r"|(?P<noun2>денег|деньги|подушк\w*|запас\w*|резерв\w*|ресурс\w*|доход\w*|срок\w*)"
    r"\s+(?:\w+\s+){0,2}?(?:\bнет\b|\bноль\b|отсутств\w*)",
    re.IGNORECASE,
)

# Уточнение чипса: «никакого сигнала» → «30 показов, 0 оплат». Это не занижение заслуг.
UNDERSTATEMENT_RE = re.compile(r"заниж|недооцен|преуменьш|обесцен|приниж", re.IGNORECASE)
# Признание отсутствия шагов своими словами: объективный поведенческий разрыв, а не догадка.
ADMITTED_NO_STEP_RE = re.compile(
    r"ничего\s+не\s+(?:сдела|нача|предприн|показ|провер)"
    r"|не\s+(?:сделал|начал|предпринял|показал|проверил)"
    r"|без\s+(?:единого\s+)?шагов",
    re.IGNORECASE,
)
EXCLUDED_LEAK_OVERLAP = 3

MAX_TRAITS_PER_SESSION = 2
MAX_TRAIT_OPS_PER_SESSION = 2
MAX_NUANCES_PER_SESSION = 3
MAX_ASSET_OPS_PER_SESSION = 2
STEM_OVERLAP_FOR_DUPLICATE = 2
ASSET_DUPLICATE_OVERLAP = 3


def _stems(text: str) -> set[str]:
    """Грубые стемы для сравнения формулировок: первых пяти букв слова достаточно."""
    words = re.findall(r"[a-zа-яё0-9]+", str(text).lower())
    return {word[:5] for word in words if len(word) >= 4}


# Длинные заголовки гипотез (10–30 слов) содержат служебную causal-лексику: она не должна
# превращать любую черту в «пересказ снятой версии». Сравниваем только смысловые стемы.
_TITLE_STOP_STEMS = {
    "почем",
    "котор",
    "удерж",
    "текущ",
    "тупик",
    "механ",
    "скрыт",
    "выгод",
    "блоки",
    "выход",
    "воспр",
    "реальн",
    "причи",
    "именно",
    "потому",
    "поэто",
    "ситуа",
    "челов",
    "польз",
    "темы",
    "вокру",
}


def _title_stems(text: str) -> set[str]:
    return _stems(text) - _TITLE_STOP_STEMS


def _has_case_vocabulary(text: str) -> str | None:
    """Возвращает предметное слово кейса, если оно попало в формулировку черты."""
    for token in re.findall(r"[a-zа-яё0-9]+", str(text).lower()):
        for word in CASE_LEXICON:
            if token.startswith(word):
                return token
    return None


# Пустой комплимент: «умный», «ответственный», «стрессоустойчивый» без цифры и без поступка.
ASSET_COMPLIMENT_RE = re.compile(
    r"^(?:очень\s+)?(?:умн\w*|талантлив\w*|способн\w*|ответственн\w*|коммуникабельн\w*|"
    r"стрессоустойчив\w*|трудолюбив\w*|целеустремлённ\w*|целеустремленн\w*|креативн\w*|"
    r"харизмат\w*|лидерск\w*|хорош\w*|сильн\w*)\b",
    re.IGNORECASE,
)


def _asset_fact_text(session: SessionFile) -> str:
    """Слова пользователя, на которые может опираться актив: запрос, зонды, парадоксы, реакции."""
    parts = [_user_words(session)]
    if session.paradox_funnel is not None:
        for round_ in session.paradox_funnel.rounds:
            for item in round_.paradoxes:
                if item.free_text:
                    parts.append(item.free_text)
    return "\n".join(parts)


def _asset_has_factual_evidence(asset_text: str, evidence: str, session: SessionFile) -> bool:
    """Актив без проверяемого факта не пишем: цифра, срок, чужое действие или дословные слова."""
    clean = " ".join(evidence.split())
    if len(clean) < 12:
        return False
    fact_text = _asset_fact_text(session)
    if not fact_text.strip():
        return False
    numbers = set(re.findall(r"\d+", clean))
    if numbers & set(re.findall(r"\d+", fact_text)):
        return True
    if ASSET_COMPLIMENT_RE.search(clean) and len(_stems(clean) & _stems(fact_text)) < 2:
        return False
    return bool(_stems(clean) & _stems(fact_text))


def _user_words(session: SessionFile) -> str:
    """Только слова самого пользователя: запрос, свободные ответы в зондах, возражения."""
    parts: list[str] = [session.raw_query or ""]
    for step in session.probes_history:
        parts.append(step.answer.free_text or "")
    if session.dossier is not None:
        for block in session.dossier.blocks:
            for interaction in block.interactions:
                parts.append(interaction.user_note or "")
    return "\n".join(parts)


def _asserts_absence(text: str) -> bool:
    return bool(ABSENCE_RE.search(text))


def _absence_supported_by_user(text: str, user_words: str) -> bool:
    """Пользователь сам сказал, что этого нет? Только тогда «нет подушки» — факт, а не фантом."""
    lowered = user_words.lower()
    for match in ABSENCE_RE.finditer(text):
        noun = (match.group("noun1") or match.group("noun2") or "").lower()[:5]
        if not noun:
            continue
        pattern = re.compile(
            rf"(?:нет|нету|ноль|нулев\w*|не\s+\w+|отсутств\w*)\W{{0,25}}{noun}|{noun}\w*\W{{0,25}}(?:нет|ноль|отсутств\w*)",
            re.IGNORECASE,
        )
        if pattern.search(lowered):
            return True
    return False


def resistance_evidence(session: SessionFile) -> profile_engine.ResistanceEvidence:
    """Считает реальные факты сопротивления по событиям сессии, а не по мнению модели."""
    challenges = 0
    acknowledged = False
    if session.dossier is not None:
        for block in session.dossier.blocks:
            if block.id == "self_deception" and block.feedback == "hit":
                acknowledged = True
            for interaction in block.interactions:
                if interaction.type == "challenge" and interaction.mode == "resistance":
                    challenges += 1
    # «Всё мимо» и свободный текст зондов — НЕ сопротивление: это промах карточек модели.
    # Сопротивление фиксируется только там, где Агент 4 в досье квалифицировал его как
    # психологическую защиту (challenge + mode=resistance). Иначе счётчик остаётся нулевым.
    denials = 0
    return profile_engine.ResistanceEvidence(
        challenges=challenges,
        denials=denials,
        acknowledged=acknowledged,
    )


def _excluded_titles(session: SessionFile) -> list[str]:
    """Заголовки отсечённых Радаром гипотез: их тезисы в память не попадают."""
    return [h.title for h in session.hypotheses_swarm if h.status == "eliminated" and h.title.strip()]


def _leaks_excluded(text: str, excluded_titles: list[str]) -> str | None:
    """Возвращает заголовок снятой версии, если формулировка памяти повторяет её тезис."""
    stems = _stems(text)
    for title in excluded_titles:
        title_stems = _title_stems(title)
        common = stems & title_stems
        # Длинный заголовок гипотезы не должен ловиться на трёх общих служебных словах:
        # пересказ — это когда общий тезис покрывает заметную долю более короткой формулировки.
        if len(common) >= EXCLUDED_LEAK_OVERLAP and len(common) / min(len(stems), len(title_stems)) >= 0.5:
            return title
    return None


def _chip_refinement_signal(session: SessionFile) -> bool:
    """Чипс калибровки + дословный текст с числами: уточнение интерфейса, а не искажение человека."""
    context = session.final_context_payload
    if context is None:
        return False
    chips = [c for c in context.confirmed_constraints if c.signal_source == "APPROXIMATE_UI_CHIP" and c.answers]
    verbatim = [item.answer or "" for item in context.open_answers]
    verbatim += [step.answer.free_text or "" for step in session.probes_history]
    return bool(chips) and any(re.search(r"\d", text) for text in verbatim)


def behavioral_gap_evidence(session: SessionFile) -> bool:
    """Объективный разрыв «декларирует / делает»: спор, отрицание или сам признал отсутствие шагов."""
    evidence = resistance_evidence(session)
    if evidence.challenges > 0 or evidence.denials > 0:
        return True
    return bool(ADMITTED_NO_STEP_RE.search(_user_words(session)))


def sanitize_patch(
    patch: MemoryPatch, session: SessionFile, base: UserProfile
) -> tuple[MemoryPatch, list[str]]:
    """Приводит патч модели к правилам памяти: лимиты, дедупликация и защита от фантомов.

    Модель может предложить черту с предметной лексикой кейса, пять однотипных фактов или
    «подушки нет» из пропущенной калибровки. Всё это отсекается здесь, до записи в профиль.
    """
    warnings: list[str] = []
    user_words = _user_words(session)
    existing_traits = list(base.traits_and_cognitive)
    excluded_titles = _excluded_titles(session)
    chip_refinement = _chip_refinement_signal(session)
    gap_evidence = behavioral_gap_evidence(session)
    risk_markers = risk_boundary.asymmetric_risk_markers(
        session.final_context_payload, base, session.strategy_space
    )

    trait_ops = []
    added_traits = 0
    trait_ops_used = 0
    reinforced: set[str] = set()
    for op in patch.trait_ops:
        if op.op != "add":
            if op.op == "reinforce" and op.item_id:
                existing = next(
                    (trait for trait in base.traits_and_cognitive if trait.id == op.item_id), None
                )
                if risk_markers and existing is not None and risk_boundary.is_pathologizing(existing.label):
                    warnings.append(
                        f"усиление {op.item_id} не записано: это ярлык на рациональную защиту от "
                        "невосполнимого риска, а не устойчивая черта"
                    )
                    continue
            if op.op == "reinforce" and (not op.item_id or op.item_id in reinforced):
                continue
            if op.op == "reinforce" and trait_ops_used >= MAX_TRAIT_OPS_PER_SESSION:
                warnings.append(
                    f"усиление {op.item_id} не записано: за сессию меняем не более {MAX_TRAIT_OPS_PER_SESSION} черт"
                )
                continue
            if op.item_id:
                reinforced.add(op.item_id)
            if op.op == "reinforce":
                trait_ops_used += 1
            trait_ops.append(op)
            continue
        label = (op.label or "").strip()
        if risk_markers and risk_boundary.is_pathologizing(label):
            warnings.append(
                f"черта «{label[:70]}» не записана: выбранный маршрут защищает от асимметричного "
                "невосполнимого риска, поэтому осторожность — ограничение среды, а не патология личности"
            )
            continue
        leaked = _leaks_excluded(label, excluded_titles)
        if leaked:
            warnings.append(
                f"черта «{label[:70]}» не записана: её тезис повторяет снятую Радаром гипотезу «{leaked[:60]}»"
            )
            continue
        if chip_refinement and UNDERSTATEMENT_RE.search(label):
            warnings.append(
                f"черта «{label[:70]}» не записана: уточнение чипса свободным текстом — это исправление "
                "неточности UI, а не занижение заслуг"
            )
            continue
        case_word = _has_case_vocabulary(label)
        if case_word:
            warnings.append(
                f"черта «{label[:70]}» не записана: в устойчивой черте нет предметной лексики кейса ({case_word})"
            )
            continue
        duplicated_fact = next(
            (item.fact for item in base.life_nuances if len(_stems(label) & _stems(item.fact)) >= 3),
            None,
        )
        if duplicated_fact:
            warnings.append(
                f"черта «{label[:70]}» не записана: она дублирует факт реальности «{duplicated_fact[:60]}»"
            )
            continue
        related = max(existing_traits, key=lambda item: len(_stems(label) & _stems(item.label)), default=None)
        if related is not None and len(_stems(label) & _stems(related.label)) >= STEM_OVERLAP_FOR_DUPLICATE:
            if related.id not in reinforced and trait_ops_used < MAX_TRAIT_OPS_PER_SESSION:
                reinforced.add(related.id)
                trait_ops_used += 1
                trait_ops.append(op.model_copy(update={"op": "reinforce", "item_id": related.id, "label": None}))
            continue
        if trait_ops_used >= MAX_TRAIT_OPS_PER_SESSION:
            warnings.append(
                f"черта «{label[:70]}» не записана: за сессию меняем не более {MAX_TRAIT_OPS_PER_SESSION} черт"
            )
            continue
        if added_traits >= MAX_TRAITS_PER_SESSION:
            warnings.append(f"черта «{label[:70]}» не записана: лимит {MAX_TRAITS_PER_SESSION} новых черты на сессию")
            continue
        added_traits += 1
        trait_ops_used += 1
        trait_ops.append(op)

    patch_nuance_traits = [
        op.label for op in trait_ops if op.op == "add" and op.label
    ]
    nuance_ops = []
    added_nuances = 0
    for op in patch.nuance_ops:
        # Память накопительная: модель не удаляет и не архивирует старое.
        # Удаление/архивация — только ручное действие пользователя в редакторе памяти.
        if op.op in {"remove", "archive"}:
            warnings.append(
                f"факт {op.item_id or '?'} не удалён и не архивирован: старая память не стирается "
                "автоматически, это делает только пользователь"
            )
            continue
        if op.op in {"add", "update_fact"}:
            fact = (op.fact or "").strip()
            if risk_markers and risk_boundary.is_pathologizing(fact):
                warnings.append(
                    f"факт «{fact[:70]}» не записан: это ярлык на рациональную защиту, а не факт реальности; "
                    "формулируй ограничение среды без диагноза"
                )
                continue
            if added_nuances >= MAX_NUANCES_PER_SESSION:
                warnings.append(f"факт «{fact[:70]}» не записан: лимит {MAX_NUANCES_PER_SESSION} новых нюансов на сессию")
                continue
            if _asserts_absence(fact) and not _absence_supported_by_user(fact, user_words):
                warnings.append(
                    f"факт «{fact[:70]}» не записан: это пропуск калибровки (NOT_PROVIDED_BY_USER), "
                    "а не доказанный ноль"
                )
                continue
            duplicated = next(
                (label for label in patch_nuance_traits if len(_stems(fact) & _stems(label)) >= 3),
                None,
            )
            if duplicated and not re.search(r"\d", fact):
                warnings.append(
                    f"факт «{fact[:70]}» не записан: он дублирует устойчивую черту, а не добавляет факт реальности"
                )
                continue
            added_nuances += 1
        nuance_ops.append(op)

    option_labels = [
        option.label
        for step in session.probes_history
        for option in step.probe.options
    ]
    contradiction_ops = []
    for op in patch.contradiction_ops:
        text = f"{op.declared or ''} {op.observed_pattern or ''} {op.defense_mechanism or ''}"
        if op.op in {"reinforce", "resolve"} and op.item_id:
            existing = next(
                (item for item in base.contradictions_and_defenses if item.id == op.item_id), None
            )
            if existing is not None:
                text = " ".join(
                    [text, existing.declared, existing.observed_pattern, existing.defense_mechanism]
                )
        if risk_markers and risk_boundary.is_pathologizing(text):
            warnings.append(
                "противоречие не записано: защита от реального асимметричного риска не является "
                "самообманом или «требованием нулевого риска»"
            )
            continue
        if op.op == "add":
            copied = next(
                (label for label in option_labels if len(_stems(text) & _stems(label)) >= 3),
                None,
            )
            if copied:
                warnings.append(
                    f"противоречие не записано: оно собрано из формулировки карточки «{copied[:60]}», "
                    "а не из действий пользователя"
                )
                continue
        leaked = _leaks_excluded(text, excluded_titles)
        if leaked:
            warnings.append(
                f"противоречие не записано: его тезис повторяет снятую Радаром гипотезу «{leaked[:60]}»"
            )
            continue
        if chip_refinement and UNDERSTATEMENT_RE.search(text):
            warnings.append(
                "противоречие не записано: уточнение чипса свободным текстом — не самообман и не занижение заслуг"
            )
            continue
        if op.op in ("add", "reinforce") and not gap_evidence:
            warnings.append(
                "противоречие не записано: в сессии нет объективного поведенческого разрыва "
                "(рациональная дилемма или дефицит данных)"
            )
            continue
        contradiction_ops.append(op)

    blind_spot_ops = []
    for op in patch.blind_spot_ops:
        if op.op == "add":
            text = f"{op.domain or ''} {op.hypothesis or ''}"
            leaked = _leaks_excluded(text, excluded_titles)
            if leaked:
                warnings.append(
                    f"слепое пятно не записано: его тезис повторяет снятую Радаром гипотезу «{leaked[:60]}»"
                )
                continue
        blind_spot_ops.append(op)

    asset_ops = []
    asset_ops_used = 0
    reinforced_assets: set[str] = set()
    for op in patch.asset_ops:
        if op.op == "add":
            asset_text = " ".join((op.asset or "").split())
            leverage = " ".join((op.leverage_potential or "").split())
            evidence = " ".join((op.evidence or "").split())
            if not asset_text or not leverage or not evidence:
                warnings.append(
                    f"актив «{asset_text[:70]}» не записан: нужны суть, рычаг применения и доказательство"
                )
                continue
            if not _asset_has_factual_evidence(asset_text, evidence, session):
                warnings.append(
                    f"актив «{asset_text[:70]}» не записан: это оценка без проверяемого факта "
                    "(нужна цифра, срок, чужое действие или дословные слова пользователя)"
                )
                continue
            related = max(
                base.assets_and_superpowers,
                key=lambda item: len(_stems(asset_text) & _stems(item.asset)),
                default=None,
            )
            if (
                related is not None
                and len(_stems(asset_text) & _stems(related.asset)) >= ASSET_DUPLICATE_OVERLAP
            ):
                if related.id not in reinforced_assets and asset_ops_used < MAX_ASSET_OPS_PER_SESSION:
                    reinforced_assets.add(related.id)
                    asset_ops_used += 1
                    asset_ops.append(
                        op.model_copy(
                            update={
                                "op": "reinforce",
                                "item_id": related.id,
                                "evidence": evidence,
                                "category": None,
                                "asset": None,
                                "leverage_potential": None,
                            }
                        )
                    )
                continue
            if asset_ops_used >= MAX_ASSET_OPS_PER_SESSION:
                warnings.append(
                    f"актив «{asset_text[:70]}» не записан: за сессию меняем не более "
                    f"{MAX_ASSET_OPS_PER_SESSION} активов"
                )
                continue
            asset_ops_used += 1
            asset_ops.append(op)
            continue

        if not op.item_id:
            continue
        if op.op == "archive":
            warnings.append(
                f"актив {op.item_id} не архивирован: старая память не стирается автоматически"
            )
            continue
        if op.op == "reinforce" and op.item_id in reinforced_assets:
            continue
        if asset_ops_used >= MAX_ASSET_OPS_PER_SESSION:
            warnings.append(
                f"операция {op.op} по активу {op.item_id} не записана: лимит "
                f"{MAX_ASSET_OPS_PER_SESSION} изменений активов за сессию"
            )
            continue
        if op.op == "reinforce":
            reinforced_assets.add(op.item_id)
        asset_ops_used += 1
        asset_ops.append(op)

    learnings_summary = []
    for item in patch.learnings_summary:
        leaked = _leaks_excluded(item, excluded_titles)
        if leaked:
            warnings.append(
                f"строка памяти «{item[:70]}» не записана: её тезис повторяет снятую Радаром гипотезу «{leaked[:60]}»"
            )
            continue
        learnings_summary.append(item)

    cleaned = patch.model_copy(
        update={
            "trait_ops": trait_ops,
            "nuance_ops": nuance_ops,
            "contradiction_ops": contradiction_ops,
            "blind_spot_ops": blind_spot_ops,
            "asset_ops": asset_ops,
            "learnings_summary": learnings_summary,
        }
    )
    return cleaned, warnings

CONTRADICTION_STATUSES = {"active", "resolved", "rejected_by_user"}
BLIND_SPOT_STATUSES = {"latent", "testing", "confirmed", "rejected"}


def interactions_signature(session: SessionFile) -> int:
    """Сколько сигналов из досье уже учтено: каждая реакция и каждый feedback-бейдж."""
    if session.dossier is None:
        return 0
    total = 0
    for block in session.dossier.blocks:
        total += len(block.interactions)
        if block.feedback:
            total += 1
    return total


def has_unsynced_interactions(session: SessionFile) -> bool:
    record = session.memory_consolidation
    if record is None or record.status != "applied":
        return True
    return interactions_signature(session) > record.synced_interactions_count


def consolidate(
    session: SessionFile,
    profile: UserProfile,
    force: bool = False,
    settings: LLMSettings | None = None,
) -> tuple[SessionFile, UserProfile, MemoryConsolidation, list[LLMRunInfo], bool]:
    """Собирает патч памяти и применяет его к профилю.

    Возвращает (сессия, профиль, запись консолидации, метаданные LLM, признак «взято из кэша»).
    """
    if session.final_context_payload is None or session.dossier is None or not session.dossier.blocks:
        raise MemoryNotReady(
            "Память консолидируется после досье: сначала собери стратегическое досье, затем синхронизируй память."
        )

    record = session.memory_consolidation
    count = interactions_signature(session)
    if record is not None and record.status == "applied" and not force and count <= record.synced_interactions_count:
        cached = record.model_copy(update={"status": "cached"})
        return session, profile, cached, [], True

    reconsolidation = bool(record and record.snapshot_before is not None and record.last_applied_patch is not None)
    if reconsolidation:
        base = profile_engine.merge_snapshot_for_reconsolidation(
            profile,
            record.snapshot_before,
            record.last_applied_patch,
            record.timestamp,
            created_items=record.created_items,
        )
        snapshot_before = record.snapshot_before
    else:
        base = profile.model_copy(deep=True)
        snapshot_before = profile.model_copy(deep=True)

    patch, run_info = memory_consolidator.consolidate(
        session.final_context_payload,
        base,
        session.hypotheses_swarm,
        session.probes_history,
        session.diagnosis_summary,
        session.dossier,
        reconsolidation=reconsolidation,
        settings=settings,
        raw_query=session.raw_query,
        funnel=session.paradox_funnel,
        strategy_space=session.strategy_space,
    )
    evidence = resistance_evidence(session)
    patch, filter_warnings = sanitize_patch(patch, session, base)
    changes, warnings = profile_engine.apply_patch(base, patch, evidence=evidence)
    warnings = filter_warnings + warnings
    if not changes and not warnings and patch.operations_count() == 0:
        warnings = ["Агент 5 не нашёл нового устойчивого знания: профиль не изменился."]

    base.updated_at = utc_now()
    touched_layers = sorted({change.layer for change in changes})
    consolidation = MemoryConsolidation(
        status="applied",
        snapshot_before=snapshot_before,
        last_applied_patch=patch,
        created_items=[change.item_id for change in changes if change.kind == "added"],
        applied_diff=changes,
        learnings_summary=list(patch.learnings_summary),
        synced_interactions_count=count,
        timestamp=utc_now(),
        note="; ".join(warnings)[:600] or None,
    )
    session.memory_consolidation = consolidation
    session.stage = "memory_synced"
    session.updated_at = utc_now()
    store.touch(
        session,
        "memory_consolidated",
        (
            f"Агент 5 применил {len(changes)} изменений "
            f"({', '.join(touched_layers) or 'без изменений'}; сигналов из досье: {count})."
        ),
    )
    return session, base, consolidation, [run_info], False


# ───────────────────────────── ручные правки профиля ─────────────────────────


def _view(profile: UserProfile) -> ProfileView:
    """Снимок профиля для API: режим памяти (demo/fresh) едет вместе с данными."""
    return ProfileView.from_profile(profile, mode=store.current_profile_mode())


def profile_view(profile: UserProfile) -> ProfileView:
    return _view(profile)


def _find_item(profile: UserProfile, layer: str, item_id: str):
    if layer not in PROFILE_LAYERS:
        raise ProfileItemNotFound(f"Неизвестный слой памяти: {layer}")
    for item in getattr(profile, layer):
        if item.id == item_id:
            return item
    raise ProfileItemNotFound(f"В слое {layer} нет записи {item_id}")


def _reject(message: str) -> None:
    raise profile_engine.ProfileEditRejected(message)


def create_nuance(profile: UserProfile, payload: NuanceCreateRequest) -> tuple[ProfileView, LifeNuanceView]:
    """Ручное добавление факта: сразу verified_by_user, TTL — по категории или вручную."""
    now = utc_now()
    nuance = LifeNuance(
        id=store.next_profile_id(profile, "life_nuances"),
        category=payload.category,
        fact=" ".join(payload.fact.split())[:400],
        impact_weight=payload.impact_weight,
        verified_by_user=payload.verified_by_user,
        created_at=now,
        last_updated=now,
        expires_at=profile_engine.compute_expires(
            payload.category,
            now=now,
            ttl_days_override=payload.ttl_days,
            explicit=payload.expires_at,
        ),
    )
    profile.life_nuances.append(nuance)
    profile.updated_at = now
    return _view(profile), LifeNuanceView.from_nuance(nuance)


def create_asset(profile: UserProfile, payload: AssetCreateRequest) -> tuple[ProfileView, AssetAndSuperpower]:
    """Ручное добавление актива: сразу user_edited, доказательство сохраняется как введено."""
    now = utc_now()
    asset = AssetAndSuperpower(
        id=store.next_profile_id(profile, "assets_and_superpowers"),
        category=payload.category,
        asset=" ".join(payload.asset.split())[:500],
        leverage_potential=" ".join((payload.leverage_potential or "").split())[:800],
        evidence=" ".join((payload.evidence or "").split())[:800],
        confidence=payload.confidence,
        source="user_edited",
        created_at=now,
        last_updated=now,
    )
    profile.assets_and_superpowers.append(asset)
    profile.updated_at = now
    return _view(profile), asset


def patch_item(
    profile: UserProfile, layer: str, item_id: str, payload: ProfileItemPatch
) -> tuple[ProfileView, str | None]:
    """Ручное редактирование записи любого слоя. Допустимые поля зависят от слоя."""
    item = _find_item(profile, layer, item_id)
    now = utc_now()
    fields = payload.changed_fields()

    if layer == "traits_and_cognitive":
        allowed = {"label", "confidence"}
        _check_fields(fields, allowed, layer)
        if "label" in fields:
            item.label = " ".join(str(fields["label"]).split())[:200]
        if "confidence" in fields:
            item.confidence = float(fields["confidence"])
        item.source = "user_edited"
        item.last_updated = now

    elif layer == "life_nuances":
        allowed = {"fact", "category", "impact_weight", "expires_at", "ttl_days", "extend_ttl", "verified_by_user"}
        _check_fields(fields, allowed, layer)
        if "fact" in fields:
            item.fact = " ".join(str(fields["fact"]).split())[:400]
        if "category" in fields:
            item.category = fields["category"]
        if "impact_weight" in fields:
            item.impact_weight = fields["impact_weight"]
        if payload.extend_ttl or "ttl_days" in fields:
            item.expires_at = profile_engine.compute_expires(
                item.category, now=now, ttl_days_override=fields.get("ttl_days")
            )
        elif "expires_at" in payload.model_fields_set:
            item.expires_at = payload.expires_at
        elif "category" in fields:
            # Смена категории без явного TTL пересчитывает срок по правилам новой категории.
            item.expires_at = profile_engine.compute_expires(item.category, now=now)
        if payload.verified_by_user is not None:
            item.verified_by_user = payload.verified_by_user
        elif payload.extend_ttl:
            item.verified_by_user = True
        item.last_updated = now

    elif layer == "contradictions_and_defenses":
        allowed = {"declared", "observed_pattern", "defense_mechanism", "resistance_level", "status"}
        _check_fields(fields, allowed, layer)
        for field in ("declared", "observed_pattern", "defense_mechanism"):
            if field in fields:
                setattr(item, field, " ".join(str(fields[field]).split())[:600])
        if "resistance_level" in fields:
            item.resistance_level = float(fields["resistance_level"])
        if "status" in fields:
            if fields["status"] not in CONTRADICTION_STATUSES:
                _reject(f"Статус противоречия должен быть одним из: {', '.join(sorted(CONTRADICTION_STATUSES))}")
            item.status = fields["status"]
        item.last_updated = now

    elif layer == "assets_and_superpowers":
        allowed = {"asset", "asset_category", "leverage_potential", "evidence", "confidence"}
        _check_fields(fields, allowed, layer)
        if "asset_category" in fields:
            item.category = fields["asset_category"]
        if "asset" in fields:
            item.asset = " ".join(str(fields["asset"]).split())[:500]
        if "leverage_potential" in fields:
            item.leverage_potential = " ".join(str(fields["leverage_potential"]).split())[:800]
        if "evidence" in fields:
            item.evidence = " ".join(str(fields["evidence"]).split())[:800]
        if "confidence" in fields:
            item.confidence = float(fields["confidence"])
        item.source = "user_edited"
        item.last_updated = now

    else:  # blind_spots
        allowed = {"hypothesis", "domain", "confidence", "status"}
        _check_fields(fields, allowed, layer)
        if "hypothesis" in fields:
            item.hypothesis = " ".join(str(fields["hypothesis"]).split())[:600]
        if "domain" in fields:
            item.domain = " ".join(str(fields["domain"]).split())[:120]
        if "confidence" in fields:
            item.confidence = float(fields["confidence"])
        if "status" in fields:
            if fields["status"] not in BLIND_SPOT_STATUSES:
                _reject(f"Статус слепой зоны должен быть одним из: {', '.join(sorted(BLIND_SPOT_STATUSES))}")
            item.status = fields["status"]
        item.last_updated = now

    if not fields and not payload.extend_ttl:
        _reject("Пустая правка: не передано ни одного поля")

    profile.updated_at = now
    return _view(profile), item_id


def _check_fields(fields: dict, allowed: set[str], layer: str) -> None:
    extra = set(fields) - allowed - {"extend_ttl"}
    if extra:
        _reject(f"Для слоя {layer} поля {', '.join(sorted(extra))} не редактируются вручную")


def delete_item(profile: UserProfile, layer: str, item_id: str) -> ProfileView:
    """Удаление записи любого слоя. Оставляем tombstone, чтобы снимок не воскресил запись."""
    item = _find_item(profile, layer, item_id)
    setattr(profile, layer, [entry for entry in getattr(profile, layer) if entry.id != item.id])
    profile.deleted_items = [t for t in profile.deleted_items if not (t.layer == layer and t.item_id == item.id)]
    from ..schemas import ProfileTombstone

    profile.deleted_items.append(ProfileTombstone(layer=layer, item_id=item.id, at=utc_now()))
    profile.updated_at = utc_now()
    return _view(profile)


__all__ = [
    "MemoryNotReady",
    "ProfileItemNotFound",
    "consolidate",
    "create_asset",
    "create_nuance",
    "delete_item",
    "has_unsynced_interactions",
    "interactions_signature",
    "patch_item",
    "profile_view",
]
