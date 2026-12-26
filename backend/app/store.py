"""Файловое хранилище: профиль (Итерация 4 — изменяемый) и пошаговые логи сессий."""

from __future__ import annotations

import json
import os
import re
import secrets
import shutil
from contextvars import ContextVar, Token
from datetime import datetime, timezone
from pathlib import Path

from . import config
from .schemas import SCHEMA_VERSION, ProfileSummary, SessionEvent, SessionFile, UserProfile, utc_now

SESSION_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")


class ProfileNotFound(RuntimeError):
    pass


class SessionNotFound(RuntimeError):
    pass


class SessionCorrupted(RuntimeError):
    pass


# ────────────────────────────── профиль ──────────────────────────────────────


# Режим памяти на время запроса. Ставится middleware из заголовка X-Razbor-Profile-Mode,
# а для сессионных ручек перекрывается режимом, записанным в саму сессию.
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


def profile_state_path(mode: str | None = None) -> Path:
    """Путь изменяемого профиля выбранного режима.

    demo: на Vercel — копия seed-файла в /tmp, локально — data/user_profile.json;
    fresh: отдельный файл чистого профиля (см. config.fresh_profile_state_path).
    """
    if normalize_profile_mode(mode or current_profile_mode()) == "fresh":
        return config.fresh_profile_state_path()
    return config.profile_state_path()


def empty_profile() -> UserProfile:
    """Пустой профиль нового пользователя: четыре слоя без единой записи."""
    return UserProfile(
        user_id=f"u_new_{secrets.token_hex(4)}",
        updated_at=utc_now(),
        note="Чистый профиль нового пользователя: память пуста, все факты появятся из сессий.",
    )


def ensure_profile_state(mode: str | None = None) -> Path:
    """Готовит файл профиля: демо копируется из репозитория, чистый создаётся пустым."""
    resolved = normalize_profile_mode(mode or current_profile_mode())
    path = profile_state_path(resolved)
    if path.exists():
        return path
    path.parent.mkdir(parents=True, exist_ok=True)
    if resolved == "fresh":
        profile = empty_profile()
        _atomic_write(path, json.loads(profile.model_dump_json()))
        return path
    seed = config.PROFILE_PATH
    if not seed.exists():
        raise ProfileNotFound(f"profile file not found: {seed}")
    if path.resolve() != seed.resolve():
        shutil.copyfile(seed, path)
    return path


def load_profile(mode: str | None = None) -> UserProfile:
    path = ensure_profile_state(mode)
    raw = json.loads(path.read_text(encoding="utf-8"))
    # Старый профиль читается как есть: миграция полей идёт через дефолты pydantic.
    return UserProfile.model_validate(raw)


def save_profile(profile: UserProfile, mode: str | None = None) -> UserProfile:
    """Атомарная запись изменяемого профиля. schema_version поднимается до актуальной."""
    profile.schema_version = SCHEMA_VERSION
    profile.updated_at = utc_now()
    path = ensure_profile_state(mode)
    _atomic_write(path, json.loads(profile.model_dump_json()))
    return profile


def reset_profile(mode: str | None = None) -> UserProfile:
    """Сброс памяти выбранного режима: демо возвращается к seed, чистый — к пустому профилю."""
    resolved = normalize_profile_mode(mode or current_profile_mode())
    path = profile_state_path(resolved)
    path.parent.mkdir(parents=True, exist_ok=True)
    if resolved == "fresh":
        profile = empty_profile()
        _atomic_write(path, json.loads(profile.model_dump_json()))
        return profile
    seed = config.PROFILE_PATH
    if not seed.exists():
        raise ProfileNotFound(f"profile file not found: {seed}")
    if path.resolve() != seed.resolve():
        shutil.copyfile(seed, path)
    return load_profile(resolved)


def profile_item_count(profile: UserProfile) -> int:
    """Сколько записей реально лежит в памяти (без служебных полей профиля)."""
    return (
        len(profile.traits_and_cognitive)
        + len(profile.life_nuances)
        + len(profile.contradictions_and_defenses)
        + len(profile.blind_spots)
    )


def import_profile(
    profile: UserProfile, mode: str | None = None, force: bool = False
) -> tuple[UserProfile, bool]:
    """Возврат памяти из браузерного снимка после холодного старта инстанса.

    По умолчанию пишем только в пустой профиль: живую серверную память снимок не затирает.
    """
    resolved = normalize_profile_mode(mode or current_profile_mode())
    current = load_profile(resolved)
    if not force and profile_item_count(current) > 0:
        return current, False
    incoming = profile.model_copy(deep=True)
    incoming.schema_version = SCHEMA_VERSION
    memo = save_profile(incoming, resolved)
    return memo, True


def next_profile_id(profile: UserProfile, layer: str) -> str:
    """Следующий свободный id слоя: T6, L7, C4, B4. Тома не переиспользуются."""
    prefixes = {
        "traits_and_cognitive": ("T", profile.traits_and_cognitive),
        "life_nuances": ("L", profile.life_nuances),
        "contradictions_and_defenses": ("C", profile.contradictions_and_defenses),
        "blind_spots": ("B", profile.blind_spots),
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
        updated_at=profile.updated_at,
    )


def profile_as_prompt_json(profile: UserProfile, now: datetime | None = None) -> str:
    """Компактный JSON для промпта Агентов 1–5 + флаги актуальности каждого факта."""
    moment = now or utc_now()
    payload = {
        "user_id": profile.user_id,
        "today": moment.date().isoformat(),
        "traits_and_cognitive": [t.model_dump(mode="json") for t in profile.traits_and_cognitive],
        "life_nuances": [
            {
                **n.model_dump(mode="json"),
                "is_expired": n.is_expired(moment),
                "is_current": n.is_current(moment),
            }
            for n in profile.life_nuances
        ],
        "contradictions_and_defenses": [c.model_dump(mode="json") for c in profile.contradictions_and_defenses],
        "blind_spots": [b.model_dump(mode="json") for b in profile.blind_spots],
        "deleted_items": [t.model_dump(mode="json") for t in profile.deleted_items],
    }
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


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
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
    return f"sess_{stamp}_{secrets.token_hex(3)}"


def session_path(session_id: str) -> Path:
    if not SESSION_ID_RE.match(session_id):
        raise SessionNotFound(f"invalid session id: {session_id!r}")
    return config.SESSIONS_DIR / f"{session_id}.json"


def _atomic_write(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def save_session(session: SessionFile) -> Path:
    session.updated_at = utc_now()
    path = session_path(session.session_id)
    _atomic_write(path, session.model_dump(mode="json"))
    return path


def load_session(session_id: str) -> SessionFile:
    path = session_path(session_id)
    if not path.exists():
        raise SessionNotFound(session_id)
    try:
        return SessionFile.model_validate_json(path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001 — файл мог быть повреждён вручную
        raise SessionCorrupted(f"{session_id}: {exc}") from exc


def touch(session: SessionFile, step: str, note: str) -> SessionFile:
    session.events.append(SessionEvent(step=step, note=note))
    return session


def list_sessions(limit: int = 20) -> list[dict]:
    config.ensure_dirs()
    items: list[dict] = []
    for path in sorted(config.SESSIONS_DIR.glob("*.json"), reverse=True)[:limit]:
        try:
            session = SessionFile.model_validate_json(path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            continue
        items.append(
            {
                "session_id": session.session_id,
                "created_at": session.created_at.isoformat(),
                "stage": session.stage,
                "raw_query": session.raw_query,
            }
        )
    return items
