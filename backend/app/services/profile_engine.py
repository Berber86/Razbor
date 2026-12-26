"""Детерминированная математика памяти (Итерация 4).

Агент 5 возвращает только дискретные команды (`MemoryPatch`): «усилить», «добавить», «снять».
Все float-значения — `confidence`, `resistance_level`, TTL — считает этот модуль, чтобы
одна и та же сессия при повторной консолидации давала тот же профиль и не накручивала
`evidence_count` дважды.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from .. import store
from ..schemas import (
    AppliedChange,
    AssetAndSuperpower,
    AssetOp,
    BlindSpot,
    BlindSpotOp,
    Contradiction,
    ContradictionOp,
    LifeNuance,
    MemoryPatch,
    NuanceOp,
    Trait,
    TraitOp,
    UserProfile,
    utc_now,
)

# TTL по категориям: энергия/здоровье протухает быстрее всего, отношения и обязательства — медленнее.
TTL_DAYS_BY_CATEGORY: dict[str, int] = {
    "health": 14,
    "finance": 90,
    "career": 90,
    "relationships": 180,
    "obligations": 180,
}

TRAIT_ADD_CONFIDENCE = 0.55
TRAIT_REINFORCE_FACTOR = 0.25
TRAIT_WEAKEN_FACTOR = 0.70
TRAIT_FLOOR = 0.10
TRAIT_CEILING = 0.98
# Сопротивление считает только код и только по фактам сессии, а не модель:
# 15% — противоречие выявлено аналитически, без единого спора;
# +25 пунктов — каждый challenge с вердиктом resistance и каждая прямая реплика отрицания в зонде;
# 10% — человек сам признал противоречие («в точку» на блок self_deception).
CONTRADICTION_BASE_RESISTANCE = 0.15
CONTRADICTION_ACKNOWLEDGED_RESISTANCE = 0.10
RESISTANCE_STEP = 0.25
RESISTANCE_CEILING = 0.95
BLIND_SPOT_ADD_CONFIDENCE = 0.30
BLIND_SPOT_CONFIRMED_CONFIDENCE = 0.85
# Актив — доказанная сильная сторона. Новый факт стартует выше догадки, но не как факт:
# 65% — первое проверяемое доказательство; повторное доказательство добавляет четверть остатка.
ASSET_ADD_CONFIDENCE = 0.65
ASSET_REINFORCE_FACTOR = 0.25
ASSET_CEILING = 0.98


@dataclass(frozen=True)
class ResistanceEvidence:
    """Реальные факты сопротивления из событий сессии.

    ``challenges`` — реакции досье, которые Агент 4 квалифицировал как ``resistance``;
    ``denials`` — только явные противоречия, зафиксированные в досье; «всё мимо» в зондах сюда не входит;
    ``acknowledged`` — человек нажал «В точку» на блок ``self_deception``, то есть признал петлю.
    """

    challenges: int = 0
    denials: int = 0
    acknowledged: bool = False

    @property
    def signals(self) -> int:
        return max(0, self.challenges) + max(0, self.denials)

    def level(self) -> float:
        """Детерминированный уровень сопротивления: без фантазий LLM и без роста от повторного apply."""
        base = CONTRADICTION_ACKNOWLEDGED_RESISTANCE if self.acknowledged else CONTRADICTION_BASE_RESISTANCE
        value = base + RESISTANCE_STEP * self.signals
        return min(RESISTANCE_CEILING, round(value, 4))


class ProfileEditRejected(ValueError):
    """Ручная правка не проходит контракт слоя (неизвестное поле, недопустимый статус)."""


def ttl_days(category: str) -> int:
    return TTL_DAYS_BY_CATEGORY.get(category, 90)


def compute_expires(
    category: str,
    *,
    now: datetime | None = None,
    ttl_days_override: int | None = None,
    explicit: datetime | None = None,
) -> datetime:
    """Срок актуальности факта: ручное значение важнее категории, категория — важнее дефолта."""
    if explicit is not None:
        return explicit
    moment = now or utc_now()
    days = int(ttl_days_override) if ttl_days_override else ttl_days(category)
    return moment + timedelta(days=days)


def _pct(value: float) -> str:
    return f"{round(value * 100)}%"


def _layer_items(profile: UserProfile, layer: str) -> list:
    return list(getattr(profile, layer))


def _find(items: list, item_id: str | None):
    if not item_id:
        return None
    return next((item for item in items if item.id == item_id), None)


def _is_tombstoned(profile: UserProfile, layer: str, item_id: str) -> bool:
    return any(tomb.layer == layer and tomb.item_id == item_id for tomb in profile.deleted_items)


# ────────────────────────────── применение патча ─────────────────────────────


def _apply_trait_op(
    profile: UserProfile, op: TraitOp, now: datetime, changes: list[AppliedChange], warnings: list[str]
) -> None:
    if op.op == "add":
        trait = Trait(
            id=store.next_profile_id(profile, "traits_and_cognitive"),
            label=" ".join((op.label or "").split())[:200],
            confidence=TRAIT_ADD_CONFIDENCE,
            evidence_count=1,
            source="inferred",
            created_at=now,
            last_updated=now,
        )
        profile.traits_and_cognitive.append(trait)
        changes.append(
            AppliedChange(
                layer="traits_and_cognitive",
                op="add",
                item_id=trait.id,
                kind="added",
                text=f"Новый паттерн {trait.id}: {trait.label} ({_pct(trait.confidence)})",
            )
        )
        return

    trait = _find(profile.traits_and_cognitive, op.item_id)
    if trait is None:
        warnings.append(f"черта {op.item_id} не найдена — операция {op.op} пропущена")
        return
    if _is_tombstoned(profile, "traits_and_cognitive", trait.id):
        warnings.append(f"черта {trait.id} удалена пользователем — не трогаем")
        return

    before = trait.confidence
    if op.op == "reinforce":
        trait.confidence = min(TRAIT_CEILING, round(before + (1.0 - before) * TRAIT_REINFORCE_FACTOR, 4))
        trait.evidence_count += 1
        changes.append(
            AppliedChange(
                layer="traits_and_cognitive",
                op="reinforce",
                item_id=trait.id,
                kind="reinforced",
                text=(
                    f"Усилен паттерн {trait.id}: {trait.label} — {_pct(before)} → {_pct(trait.confidence)}, "
                    f"подтверждений {trait.evidence_count}"
                ),
            )
        )
    else:
        trait.confidence = max(TRAIT_FLOOR, round(before * TRAIT_WEAKEN_FACTOR, 4))
        changes.append(
            AppliedChange(
                layer="traits_and_cognitive",
                op="weaken",
                item_id=trait.id,
                kind="weakened",
                text=f"Ослаблен паттерн {trait.id}: {trait.label} — {_pct(before)} → {_pct(trait.confidence)}",
            )
        )
    trait.last_updated = now


def _apply_nuance_op(
    profile: UserProfile, op: NuanceOp, now: datetime, changes: list[AppliedChange], warnings: list[str]
) -> None:
    if op.op == "add":
        category = op.category or "obligations"
        nuance = LifeNuance(
            id=store.next_profile_id(profile, "life_nuances"),
            category=category,
            fact=" ".join((op.fact or "").split())[:400],
            impact_weight=op.impact_weight or "medium",
            verified_by_user=False,
            created_at=now,
            last_updated=now,
            expires_at=compute_expires(category, now=now, explicit=op.expires_at),
        )
        profile.life_nuances.append(nuance)
        changes.append(
            AppliedChange(
                layer="life_nuances",
                op="add",
                item_id=nuance.id,
                kind="added",
                text=(
                    f"Новый нюанс {nuance.id} ({category}, {nuance.impact_weight}): {nuance.fact} "
                    f"— актуален до {nuance.expires_at.date().isoformat()}"
                ),
            )
        )
        return

    nuance = _find(profile.life_nuances, op.item_id)
    if nuance is None:
        warnings.append(f"факт {op.item_id} не найден — операция {op.op} пропущена")
        return
    if _is_tombstoned(profile, "life_nuances", nuance.id):
        warnings.append(f"факт {nuance.id} удалён пользователем — не трогаем")
        return

    if op.op == "remove":
        profile.life_nuances = [item for item in profile.life_nuances if item.id != nuance.id]
        _add_tombstone(profile, "life_nuances", nuance.id, now)
        changes.append(
            AppliedChange(
                layer="life_nuances",
                op="remove",
                item_id=nuance.id,
                kind="removed",
                text=f"Удалён факт {nuance.id}: {nuance.fact}",
            )
        )
        return

    if op.op == "archive":
        nuance.expires_at = now
        nuance.last_updated = now
        changes.append(
            AppliedChange(
                layer="life_nuances",
                op="archive",
                item_id=nuance.id,
                kind="archived",
                text=f"Факт {nuance.id} помечен неактуальным (устарел): {nuance.fact}",
            )
        )
        return

    if op.op == "refresh_ttl":
        nuance.expires_at = compute_expires(nuance.category, now=now, explicit=op.expires_at)
        nuance.verified_by_user = True
        nuance.last_updated = now
        changes.append(
            AppliedChange(
                layer="life_nuances",
                op="refresh_ttl",
                item_id=nuance.id,
                kind="refreshed",
                text=f"Продлён срок актуальности {nuance.id} до {nuance.expires_at.date().isoformat()}",
            )
        )
        return

    # update_fact
    if op.fact:
        nuance.fact = " ".join(op.fact.split())[:400]
    if op.category:
        nuance.category = op.category
    if op.impact_weight:
        nuance.impact_weight = op.impact_weight
    nuance.expires_at = compute_expires(nuance.category, now=now, explicit=op.expires_at)
    nuance.last_updated = now
    changes.append(
        AppliedChange(
            layer="life_nuances",
            op="update_fact",
            item_id=nuance.id,
            kind="updated",
            text=(
                f"Обновлён факт {nuance.id} ({nuance.category}): {nuance.fact} "
                f"— актуален до {nuance.expires_at.date().isoformat()}"
            ),
        )
    )


def _apply_contradiction_op(
    profile: UserProfile,
    op: ContradictionOp,
    now: datetime,
    changes: list[AppliedChange],
    warnings: list[str],
    evidence: ResistanceEvidence,
) -> None:
    if op.op == "add":
        contradiction = Contradiction(
            id=store.next_profile_id(profile, "contradictions_and_defenses"),
            declared=" ".join((op.declared or "").split())[:400],
            observed_pattern=" ".join((op.observed_pattern or "").split())[:600],
            defense_mechanism=" ".join((op.defense_mechanism or "").split())[:400],
            resistance_level=evidence.level(),
            evidence_count=1,
            status="active",
            last_updated=now,
        )
        profile.contradictions_and_defenses.append(contradiction)
        changes.append(
            AppliedChange(
                layer="contradictions_and_defenses",
                op="add",
                item_id=contradiction.id,
                kind="added",
                text=(
                    f"Зафиксировано противоречие {contradiction.id}: «{contradiction.declared}» "
                    f"против «{contradiction.observed_pattern}» — сопротивление "
                    f"{_pct(contradiction.resistance_level)} "
                    f"(фактов сопротивления в сессии: {evidence.signals}"
                    f"{', противоречие признано' if evidence.acknowledged else ''})"
                ),
            )
        )
        return

    contradiction = _find(profile.contradictions_and_defenses, op.item_id)
    if contradiction is None:
        warnings.append(f"противоречие {op.item_id} не найдено — операция {op.op} пропущена")
        return
    if contradiction.status == "rejected_by_user":
        warnings.append(f"противоречие {contradiction.id} отмечено пользователем как ошибочное — не трогаем")
        return
    if _is_tombstoned(profile, "contradictions_and_defenses", contradiction.id):
        warnings.append(f"противоречие {contradiction.id} удалено пользователем — не трогаем")
        return

    if op.op == "resolve":
        contradiction.status = "resolved"
        contradiction.last_updated = now
        changes.append(
            AppliedChange(
                layer="contradictions_and_defenses",
                op="resolve",
                item_id=contradiction.id,
                kind="resolved",
                text=f"Противоречие {contradiction.id} переведено в «решено»",
            )
        )
        return

    before = contradiction.resistance_level
    # Уровень не накручивается за повторный apply: берём максимум из накопленного и фактов сессии.
    contradiction.resistance_level = max(round(before, 4), evidence.level())
    contradiction.evidence_count += 1
    contradiction.status = "active"
    contradiction.last_updated = now
    changes.append(
        AppliedChange(
            layer="contradictions_and_defenses",
            op="reinforce",
            item_id=contradiction.id,
            kind="reinforced",
            text=(
                f"Усилена защита {contradiction.id} («{contradiction.defense_mechanism}»): сопротивление "
                f"{_pct(before)} → {_pct(contradiction.resistance_level)} "
                f"(фактов сопротивления в сессии: {evidence.signals}), случаев {contradiction.evidence_count}"
            ),
        )
    )


def _apply_blind_spot_op(
    profile: UserProfile, op: BlindSpotOp, now: datetime, changes: list[AppliedChange], warnings: list[str]
) -> None:
    if op.op == "add":
        spot = BlindSpot(
            id=store.next_profile_id(profile, "blind_spots"),
            domain=" ".join((op.domain or "").split())[:120],
            hypothesis=" ".join((op.hypothesis or "").split())[:600],
            confidence=BLIND_SPOT_ADD_CONFIDENCE,
            status="latent",
            last_updated=now,
        )
        profile.blind_spots.append(spot)
        changes.append(
            AppliedChange(
                layer="blind_spots",
                op="add",
                item_id=spot.id,
                kind="added",
                text=f"Новая слепая зона {spot.id} ({spot.domain}): {spot.hypothesis}",
            )
        )
        return

    spot = _find(profile.blind_spots, op.item_id)
    if spot is None:
        warnings.append(f"слепая зона {op.item_id} не найдена — операция {op.op} пропущена")
        return
    if _is_tombstoned(profile, "blind_spots", spot.id):
        warnings.append(f"слепая зона {spot.id} удалена пользователем — не трогаем")
        return
    if spot.status == "rejected" and op.op != "reject":
        warnings.append(f"слепая зона {spot.id} отклонена пользователем — не трогаем")
        return

    if op.op == "promote_to_confirmed":
        before = spot.confidence
        spot.confidence = max(before, BLIND_SPOT_CONFIRMED_CONFIDENCE)
        spot.status = "confirmed"
        spot.last_updated = now
        changes.append(
            AppliedChange(
                layer="blind_spots",
                op="promote_to_confirmed",
                item_id=spot.id,
                kind="confirmed",
                text=f"Слепое пятно {spot.id} подтверждено: {spot.hypothesis} ({_pct(spot.confidence)})",
            )
        )
        return

    spot.status = "rejected"
    spot.last_updated = now
    changes.append(
        AppliedChange(
            layer="blind_spots",
            op="reject",
            item_id=spot.id,
            kind="rejected",
            text=f"Слепое пятно {spot.id} отклонено: {spot.hypothesis}",
        )
    )


def _apply_asset_op(
    profile: UserProfile, op: AssetOp, now: datetime, changes: list[AppliedChange], warnings: list[str]
) -> None:
    """Активы: add → 65%, reinforce → четверть остатка до 98%, update → формулировка, archive → tombstone."""
    if op.op == "add":
        asset = AssetAndSuperpower(
            id=store.next_profile_id(profile, "assets_and_superpowers"),
            category=op.category or "skill",
            asset=" ".join((op.asset or "").split())[:500],
            leverage_potential=" ".join((op.leverage_potential or "").split())[:800],
            evidence=" ".join((op.evidence or "").split())[:800],
            confidence=ASSET_ADD_CONFIDENCE,
            source="inferred",
            created_at=now,
            last_updated=now,
        )
        profile.assets_and_superpowers.append(asset)
        changes.append(
            AppliedChange(
                layer="assets_and_superpowers",
                op="add",
                item_id=asset.id,
                kind="added",
                text=(
                    f"Новый актив {asset.id} ({asset.category}): {asset.asset} "
                    f"({_pct(asset.confidence)}); доказательство: {asset.evidence}"
                ),
            )
        )
        return

    asset = _find(profile.assets_and_superpowers, op.item_id)
    if asset is None:
        warnings.append(f"актив {op.item_id} не найден — операция {op.op} пропущена")
        return
    if _is_tombstoned(profile, "assets_and_superpowers", asset.id):
        warnings.append(f"актив {asset.id} удалён пользователем — не трогаем")
        return

    if op.op == "archive":
        profile.assets_and_superpowers = [
            item for item in profile.assets_and_superpowers if item.id != asset.id
        ]
        _add_tombstone(profile, "assets_and_superpowers", asset.id, now)
        changes.append(
            AppliedChange(
                layer="assets_and_superpowers",
                op="archive",
                item_id=asset.id,
                kind="archived",
                text=f"Актив {asset.id} снят как неактуальный: {asset.asset}",
            )
        )
        return

    if op.op == "reinforce":
        before = asset.confidence
        asset.confidence = min(ASSET_CEILING, round(before + (1.0 - before) * ASSET_REINFORCE_FACTOR, 4))
        if op.evidence:
            asset.evidence = " ".join(op.evidence.split())[:800]
        asset.last_updated = now
        changes.append(
            AppliedChange(
                layer="assets_and_superpowers",
                op="reinforce",
                item_id=asset.id,
                kind="reinforced",
                text=(
                    f"Усилен актив {asset.id}: {asset.asset} — {_pct(before)} → {_pct(asset.confidence)}"
                    + (f"; новое доказательство: {asset.evidence}" if op.evidence else "")
                ),
            )
        )
        return

    # update: уточняем формулировку и доказательство, уверенность не пересчитываем.
    if op.category:
        asset.category = op.category
    if op.asset:
        asset.asset = " ".join(op.asset.split())[:500]
    if op.leverage_potential:
        asset.leverage_potential = " ".join(op.leverage_potential.split())[:800]
    if op.evidence:
        asset.evidence = " ".join(op.evidence.split())[:800]
    asset.last_updated = now
    changes.append(
        AppliedChange(
            layer="assets_and_superpowers",
            op="update",
            item_id=asset.id,
            kind="updated",
            text=f"Актив {asset.id} уточнён ({asset.category}): {asset.asset} ({_pct(asset.confidence)})",
        )
    )


def _add_tombstone(profile: UserProfile, layer: str, item_id: str, now: datetime) -> None:
    from ..schemas import ProfileTombstone

    profile.deleted_items = [t for t in profile.deleted_items if not (t.layer == layer and t.item_id == item_id)]
    profile.deleted_items.append(ProfileTombstone(layer=layer, item_id=item_id, at=now))


def apply_patch(
    profile: UserProfile,
    patch: MemoryPatch,
    now: datetime | None = None,
    evidence: ResistanceEvidence | None = None,
) -> tuple[list[AppliedChange], list[str]]:
    """Применяет патч к профилю in-place. Возвращает (что изменилось, предупреждения).

    ``evidence`` — факты сопротивления из файла сессии: их собирает код, не модель,
    поэтому ``resistance_level`` нельзя «попросить» у LLM.
    """
    moment = now or utc_now()
    resistance = evidence or ResistanceEvidence()
    changes: list[AppliedChange] = []
    warnings: list[str] = []

    for op in patch.trait_ops:
        _apply_trait_op(profile, op, moment, changes, warnings)
    for op in patch.nuance_ops:
        _apply_nuance_op(profile, op, moment, changes, warnings)
    for op in patch.contradiction_ops:
        _apply_contradiction_op(profile, op, moment, changes, warnings, resistance)
    for op in patch.blind_spot_ops:
        _apply_blind_spot_op(profile, op, moment, changes, warnings)
    for op in patch.asset_ops:
        _apply_asset_op(profile, op, moment, changes, warnings)

    return changes, warnings


# ───────────────────── пересборка базы при повторной консолидации ─────────────────────


def merge_snapshot_for_reconsolidation(
    current: UserProfile,
    snapshot: UserProfile,
    patch: MemoryPatch | None,
    applied_at: datetime,
    created_items: list[str] | None = None,
) -> UserProfile:
    """Готовит профиль-базу для повторной консолидации без двойного evidence_count.

    Логика: берём снимок «до патча» этой сессии, поверх кладём всё, что появилось или
    изменилось после (ручные правки, патчи других сессий — у них `last_updated` позже),
    и не воскрешаем то, что пользователь удалил (tombstones).
    """
    touched: dict[str, set[str]] = {
        "traits_and_cognitive": set(),
        "life_nuances": set(),
        "contradictions_and_defenses": set(),
        "blind_spots": set(),
        "assets_and_superpowers": set(),
    }
    if patch is not None:
        touched["traits_and_cognitive"] = {op.item_id for op in patch.trait_ops if op.item_id}
        touched["life_nuances"] = {op.item_id for op in patch.nuance_ops if op.item_id}
        touched["contradictions_and_defenses"] = {op.item_id for op in patch.contradiction_ops if op.item_id}
        touched["blind_spots"] = {op.item_id for op in patch.blind_spot_ops if op.item_id}
        touched["assets_and_superpowers"] = {op.item_id for op in patch.asset_ops if op.item_id}

    # Новые id, созданные патчем, в снимке отсутствуют: их нельзя восстанавливать.
    created = set(created_items or [])
    restored = snapshot.model_copy(deep=True)

    for layer, touched_ids in touched.items():
        snapshot_items = {item.id: item for item in _layer_items(snapshot, layer)}
        current_items = {item.id: item for item in _layer_items(current, layer)}
        merged: list = []
        for item in _layer_items(snapshot, layer):
            current_item = current_items.get(item.id)
            if item.id in touched_ids and current_item is not None:
                edited_later = (current_item.last_updated or applied_at) > applied_at
                edited_by_user = getattr(current_item, "source", "inferred") == "user_edited"
                if edited_later or edited_by_user:
                    merged.append(current_item.model_copy(deep=True))
                    continue
                merged.append(item.model_copy(deep=True))
                continue
            merged.append(item.model_copy(deep=True))

        for item_id, item in current_items.items():
            if item_id in snapshot_items:
                continue
            edited_later = (item.last_updated or applied_at) > applied_at
            edited_by_user = getattr(item, "source", "inferred") == "user_edited"
            if item_id in created and not (edited_later or edited_by_user):
                # создано патчем этой сессии — откатываем, его пересоздаст Агент 5
                continue
            if item_id in touched_ids and not (edited_later or edited_by_user):
                continue
            merged.append(item.model_copy(deep=True))

        setattr(restored, layer, merged)

    tombstones = {(tomb.layer, tomb.item_id) for tomb in current.deleted_items}
    for layer in touched:
        items = [item for item in _layer_items(restored, layer) if (layer, item.id) not in tombstones]
        setattr(restored, layer, items)

    restored.deleted_items = [tomb.model_copy(deep=True) for tomb in current.deleted_items]
    restored.user_id = current.user_id
    restored.note = current.note
    return restored


__all__ = [
    "ProfileEditRejected",
    "TTL_DAYS_BY_CATEGORY",
    "apply_patch",
    "compute_expires",
    "merge_snapshot_for_reconsolidation",
    "ttl_days",
]
