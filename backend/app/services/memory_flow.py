"""Оркестрация Итерации 4: консолидация памяти и ручное редактирование профиля.

Правила:
  * патч применяет только код (``profile_engine``), модель возвращает дискретные команды;
  * повторная консолидация той же сессии не накручивает ``evidence_count``: база откатывается
    к снимку «до патча», поверх остаются ручные правки и результаты других сессий;
  * все реакции сессии остаются в её файле, история изменений профиля видна в ответе.
"""

from __future__ import annotations

from .. import store
from ..schemas import (
    LifeNuance,
    LifeNuanceView,
    LLMRunInfo,
    LLMSettings,
    MemoryConsolidation,
    NuanceCreateRequest,
    ProfileItemPatch,
    ProfileView,
    SessionFile,
    UserProfile,
    utc_now,
)
from . import memory_consolidator, profile_engine


class MemoryNotReady(RuntimeError):
    """Досье ещё не собрано: консолидировать нечего."""


class ProfileItemNotFound(RuntimeError):
    """В профиле нет записи с таким id в этом слое."""


PROFILE_LAYERS = (
    "traits_and_cognitive",
    "life_nuances",
    "contradictions_and_defenses",
    "blind_spots",
)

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
    )
    changes, warnings = profile_engine.apply_patch(base, patch)
    if not changes and not warnings and patch.operations_count() == 0:
        warnings = ["Агент 5 не нашёл нового устойчивого знания: профиль не изменился."]

    store.save_profile(base)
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
    store.save_session(session)
    return session, base, consolidation, [run_info], False


# ───────────────────────────── ручные правки профиля ─────────────────────────


def _view(profile: UserProfile) -> ProfileView:
    """Снимок профиля для API: режим памяти (demo/fresh) едет вместе с данными."""
    return ProfileView.from_profile(profile, mode=store.current_profile_mode())


def profile_view(profile: UserProfile | None = None) -> ProfileView:
    return _view(profile or store.load_profile())


def _find_item(profile: UserProfile, layer: str, item_id: str):
    if layer not in PROFILE_LAYERS:
        raise ProfileItemNotFound(f"Неизвестный слой памяти: {layer}")
    for item in getattr(profile, layer):
        if item.id == item_id:
            return item
    raise ProfileItemNotFound(f"В слое {layer} нет записи {item_id}")


def _reject(message: str) -> None:
    raise profile_engine.ProfileEditRejected(message)


def create_nuance(payload: NuanceCreateRequest) -> tuple[ProfileView, LifeNuanceView]:
    """Ручное добавление факта: сразу verified_by_user, TTL — по категории или вручную."""
    profile = store.load_profile()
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
    store.save_profile(profile)
    return _view(profile), LifeNuanceView.from_nuance(nuance)


def patch_item(layer: str, item_id: str, payload: ProfileItemPatch) -> tuple[ProfileView, str | None]:
    """Ручное редактирование записи любого слоя. Допустимые поля зависят от слоя."""
    profile = store.load_profile()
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

    store.save_profile(profile)
    return _view(profile), item_id


def _check_fields(fields: dict, allowed: set[str], layer: str) -> None:
    extra = set(fields) - allowed - {"extend_ttl"}
    if extra:
        _reject(f"Для слоя {layer} поля {', '.join(sorted(extra))} не редактируются вручную")


def delete_item(layer: str, item_id: str) -> ProfileView:
    """Удаление записи любого слоя. Оставляем tombstone, чтобы снимок не воскресил запись."""
    profile = store.load_profile()
    item = _find_item(profile, layer, item_id)
    setattr(profile, layer, [entry for entry in getattr(profile, layer) if entry.id != item.id])
    profile.deleted_items = [t for t in profile.deleted_items if not (t.layer == layer and t.item_id == item.id)]
    from ..schemas import ProfileTombstone

    profile.deleted_items.append(ProfileTombstone(layer=layer, item_id=item.id, at=utc_now()))
    store.save_profile(profile)
    return _view(profile)


__all__ = [
    "MemoryNotReady",
    "ProfileItemNotFound",
    "consolidate",
    "create_nuance",
    "delete_item",
    "has_unsynced_interactions",
    "interactions_signature",
    "patch_item",
    "profile_view",
]
