"""Stateless-помощники: память пользователя НЕ хранится на сервере.

Профиль живёт только в localStorage браузера и приходит в каждом запросе.
Сессии тоже не пишутся на диск: клиент присылает снимок сессии, сервер возвращает
обновлённый снимок. Никаких /tmp, файлов и глобальных профилей на сервере нет.
"""

from __future__ import annotations

import json
import re
import secrets
from contextvars import ContextVar, Token
from datetime import datetime, timezone

from . import config
from .schemas import (
    SCHEMA_VERSION,
    ProfileSummary,
    ProfileView,
    SessionEvent,
    SessionFile,
    UserProfile,
    utc_now,
)

SESSION_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")

# Режим памяти на время запроса. Продуктовый дефолт — fresh; demo оставлен
# только для тестов и обратной совместимости API. Режим не влияет на хранение:
# профиль всегда приходит от клиента.
_profile_mode: ContextVar[str] = ContextVar("razbor_profile_mode", default=config.DEFAULT_PROFILE_MODE)


def normalize_profile_mode(raw: str | None) -> str:
    value = (raw or "").strip().lower()
    return value if value in config.PROFILE_MODES else config.DEFAULT_PROFILE_MODE


def current_profile_mode() -> str:
    return _profile_mode.get()


def use_profile_mode(mode: str | None) -> Token:
    """Переключить режим памяти в текущем запросе. Возвращает токен для отката."""
    return _profile_mode.set(normalize_profile_mode(mode))


def reset_profile_mode(token: Token) -> None:
    _profile_mode.reset(token)


def empty_profile() -> UserProfile:
    """Пустой профиль нового пользователя: пять слоёв без единой записи."""
    return UserProfile(
        user_id=f"u_local_{secrets.token_hex(6)}",
        updated_at=utc_now(),
        note="Личная память в этом браузере: сервер не хранит и не видит её.",
    )


def profile_from_view(view: ProfileView) -> UserProfile:
    """Профиль из localStorage → доменная модель. TTL-флаг is_expired не сохраняем."""
    profile = UserProfile.model_validate(view.model_dump(exclude={"mode"}))
    profile.schema_version = SCHEMA_VERSION
    return profile


def view_from_profile(profile: UserProfile, mode: str | None = None, now: datetime | None = None) -> ProfileView:
    return ProfileView.from_profile(
        profile,
        now=now,
        mode=normalize_profile_mode(mode or current_profile_mode()),
    )


def profile_item_count(profile: UserProfile) -> int:
    """Сколько записей реально лежит в памяти (без служебных полей профиля)."""
    return (
        len(profile.traits_and_cognitive)
        + len(profile.life_nuances)
        + len(profile.contradictions_and_defenses)
        + len(profile.blind_spots)
        + len(profile.assets_and_superpowers)
    )


def next_profile_id(profile: UserProfile, layer: str) -> str:
    """Следующий свободный id слоя: T6, L7, C4, B4, A3. Номера не переиспользуются."""
    prefixes = {
        "traits_and_cognitive": ("T", profile.traits_and_cognitive),
        "life_nuances": ("L", profile.life_nuances),
        "contradictions_and_defenses": ("C", profile.contradictions_and_defenses),
        "blind_spots": ("B", profile.blind_spots),
        "assets_and_superpowers": ("A", profile.assets_and_superpowers),
    }
    prefix, items = prefixes[layer]
    used: set[int] = set()
    for item in items:
        match = re.fullmatch(rf"{prefix}(\d+)", item.id)
        if match:
            used.add(int(match.group(1)))
    # id удалённых записей не переиспользуем: иначе удалённый паттерн «воскресает» под тем же номером
    for tomb in profile.deleted_items:
        if tomb.layer != layer:
            continue
        match = re.fullmatch(rf"{prefix}(\d+)", tomb.item_id)
        if match:
            used.add(int(match.group(1)))
    number = 1
    while number in used:
        number += 1
    return f"{prefix}{number}"


def profile_summary(profile: UserProfile) -> ProfileSummary:
    now = utc_now()
    current = sum(1 for n in profile.life_nuances if n.is_current(now))
    return ProfileSummary(
        user_id=profile.user_id,
        traits_count=len(profile.traits_and_cognitive),
        current_facts_count=current,
        stale_facts_count=len(profile.life_nuances) - current,
        blind_spots_count=len(profile.blind_spots),
        assets_count=len(profile.assets_and_superpowers),
        updated_at=profile.updated_at,
    )


ASSET_CATEGORY_LABELS = {
    "skill": "навык",
    "traction": "трекшн",
    "resilience": "резерв прочности",
    "resource": "ресурс",
    "network": "связи и сеть",
}


def serialize_full_profile_for_llm(profile: UserProfile, now: datetime | None = None) -> str:
    """100% накопленной памяти для промптов: без top-k, срезов и фильтрации.

    Все пять слоёв уходят целиком. Активы — отдельным явным массивом
    ``assets_and_superpowers``: агенты должны видеть сильные стороны так же полно, как ограничения.
    Просроченные ``life_nuances`` не выкидываются:
    они помечаются ``is_expired``/``is_current``, чтобы агент видел и старые, и текущие
    обстоятельства. ``deleted_items`` оставлены как защита от воскрешения удалённых записей.
    """
    moment = now or utc_now()
    payload = {
        "user_id": profile.user_id,
        "today": moment.date().isoformat(),
        "traits_and_cognitive": [item.model_dump(mode="json") for item in profile.traits_and_cognitive],
        "life_nuances": [
            {
                **item.model_dump(mode="json"),
                "is_expired": item.is_expired(moment),
                "is_current": item.is_current(moment),
            }
            for item in profile.life_nuances
        ],
        "contradictions_and_defenses": [
            item.model_dump(mode="json") for item in profile.contradictions_and_defenses
        ],
        "blind_spots": [item.model_dump(mode="json") for item in profile.blind_spots],
        # Явный блок: активы не тонут среди ограничений и всегда доступны каждому агенту.
        "assets_and_superpowers": [
            {
                **item.model_dump(mode="json"),
                "category_label": ASSET_CATEGORY_LABELS.get(item.category, item.category),
            }
            for item in profile.assets_and_superpowers
        ],
        "deleted_items": [item.model_dump(mode="json") for item in profile.deleted_items],
    }
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


def profile_as_prompt_json(profile: UserProfile, now: datetime | None = None) -> str:
    """Обратная совместимость: раньше это был единственный сериализатор профиля."""
    return serialize_full_profile_for_llm(profile, now)


def stale_facts_payload(profile: UserProfile, now: datetime | None = None) -> str:
    """Просроченные нюансы отдельным блоком: их нельзя подавать как текущую реальность."""
    moment = now or utc_now()
    stale = [
        {
            "id": n.id,
            "category": n.category,
            "fact": n.fact,
            "impact_weight": n.impact_weight,
            "expires_at": n.expires_at.isoformat() if n.expires_at else None,
            "why": "срок актуальности истёк — использовать только как гипотезу и перепроверять при релевантности",
        }
        for n in profile.life_nuances
        if n.is_expired(moment)
    ]
    return json.dumps(stale, ensure_ascii=False, separators=(",", ":"))


# ────────────────────────────── сессии ───────────────────────────────────────


def new_session_id() -> str:
    """Новый id сессии. Файла на сервере нет: состояние живёт на клиенте."""
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
    return f"sess_{stamp}_{secrets.token_hex(3)}"


def touch(session: SessionFile, step: str, note: str) -> SessionFile:
    session.events.append(SessionEvent(step=step, note=note))
    return session
