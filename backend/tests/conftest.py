from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from urllib.parse import urlparse

import httpx
import pytest
from fastapi.testclient import TestClient

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from backend.app import store
from backend.app.main import app
from backend.app.schemas import ProfileMode, ProfileView, UserProfile

SESSION_PATH_RE = re.compile(r"^/api/session/([^/]+)(?:/|$)")


# ── тестовая совместимость со старыми прямыми вызовами store ─────────────────
# Продовый store больше не умеет читать/писать профиль и сессии. В тестах
# направляем эти функции в локальное состояние текущего TestClient.
CURRENT_CLIENT: LocalStateClient | None = None


def _test_load_session(session_id: str):
    from backend.app.schemas import SessionFile

    if CURRENT_CLIENT is None or session_id not in CURRENT_CLIENT.sessions:
        raise RuntimeError(f"session not found in test storage: {session_id}")
    return SessionFile.model_validate(CURRENT_CLIENT.sessions[session_id])


def _test_save_session(session):
    if CURRENT_CLIENT is None:
        raise RuntimeError("test client is not active")
    data = session.model_dump(mode="json") if hasattr(session, "model_dump") else dict(session)
    CURRENT_CLIENT._store_session(data)


_FALLBACK_DEMO = UserProfile.model_validate(
    json.loads((REPO_ROOT / "data" / "user_profile.json").read_text(encoding="utf-8"))
)


def _test_load_profile(mode: str | None = None):
    if CURRENT_CLIENT is None:
        return _FALLBACK_DEMO.model_copy(deep=True)
    resolved = mode or CURRENT_CLIENT.default_mode
    if resolved not in CURRENT_CLIENT.profiles:
        resolved = CURRENT_CLIENT.default_mode
    return store.profile_from_view(CURRENT_CLIENT.profiles[resolved])


def _test_save_profile(profile, mode: str | None = None):
    if CURRENT_CLIENT is None:
        raise RuntimeError("test client is not active")
    resolved = mode or CURRENT_CLIENT.default_mode
    from backend.app.schemas import ProfileView

    CURRENT_CLIENT.profiles[resolved] = ProfileView.from_profile(profile, mode=resolved)
    CURRENT_CLIENT._save_profile_to_file(resolved)
    return profile


store.load_session = _test_load_session  # type: ignore[attr-defined]
store.save_session = _test_save_session  # type: ignore[attr-defined]
store.load_profile = _test_load_profile  # type: ignore[attr-defined]
store.save_profile = _test_save_profile  # type: ignore[attr-defined]


def _seed_profile(mode: ProfileMode) -> UserProfile:
    raw = json.loads((REPO_ROOT / "data" / "user_profile.json").read_text(encoding="utf-8"))
    profile = UserProfile.model_validate(raw)
    if mode == "fresh":
        return store.empty_profile()
    return profile


def _view(profile: UserProfile, mode: ProfileMode) -> ProfileView:
    return ProfileView.from_profile(profile, mode=mode)


class LocalStateClient(TestClient):
    """Эмуляция localStorage браузера для backend-тестов.

    Продовый сервер stateless: каждый запрос обязан нести профиль и снимок сессии.
    Обёртка делает это автоматически, как фронтенд, и хранит состояние в tmp-файлах,
    чтобы старые тесты могли проверять «сохранено на диск» (в тестах это localStorage).
    """

    def __init__(self, *args, storage_dir: Path, default_mode: ProfileMode, **kwargs):
        super().__init__(*args, **kwargs)
        self.storage_dir = storage_dir
        self.sessions_dir = storage_dir / "sessions"
        self.sessions_dir.mkdir(parents=True, exist_ok=True)
        self.profile_state = storage_dir / "user_profile.json"
        self.fresh_profile_state = storage_dir / "user_profile_fresh.json"
        self.default_mode = default_mode
        global CURRENT_CLIENT
        CURRENT_CLIENT = self
        self.sessions: dict[str, dict] = {}
        self.session_order: list[str] = []
        self.profiles: dict[ProfileMode, ProfileView] = {}
        for mode in ("demo", "fresh"):
            path = self.profile_state if mode == "demo" else self.fresh_profile_state
            profile = _seed_profile(mode)
            path.write_text(profile.model_dump_json(indent=2), encoding="utf-8")
            self.profiles[mode] = _view(profile, mode)

    def __exit__(self, *args):
        global CURRENT_CLIENT
        if CURRENT_CLIENT is self:
            CURRENT_CLIENT = None
        return super().__exit__(*args)

    # ── localStorage-совместимые хелперы ──────────────────────────────────────
    @property
    def profile_view(self) -> ProfileView:
        return self.profiles[self.default_mode]

    def _profile_path(self, mode: ProfileMode) -> Path:
        return self.profile_state if mode == "demo" else self.fresh_profile_state

    def _sync_profile_from_file(self, mode: ProfileMode) -> None:
        path = self._profile_path(mode)
        if not path.exists():
            return
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            profile = UserProfile.model_validate(raw)
        except Exception:  # noqa: BLE001
            return
        self.profiles[mode] = _view(profile, mode)

    def _save_profile_to_file(self, mode: ProfileMode) -> None:
        view = self.profiles[mode]
        profile = store.profile_from_view(view)
        self._profile_path(mode).write_text(profile.model_dump_json(indent=2), encoding="utf-8")

    def drop_session(self, session_id: str) -> None:
        self.sessions.pop(session_id, None)
        self.session_order = [item for item in self.session_order if item != session_id]
        path = self.sessions_dir / f"{session_id}.json"
        if path.exists():
            path.unlink()

    def _store_session(self, session: dict) -> None:
        session_id = session["session_id"]
        if session_id not in self.sessions:
            self.session_order.append(session_id)
        self.sessions[session_id] = session
        (self.sessions_dir / f"{session_id}.json").write_text(
            json.dumps(session, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    def _session_file_missing(self, session_id: str) -> bool:
        return not (self.sessions_dir / f"{session_id}.json").exists()

    def _synthetic(self, method: str, url: str, payload, status_code: int = 200) -> httpx.Response:
        request = httpx.Request(method, f"http://testserver{urlparse(url).path}")
        return httpx.Response(status_code, json=payload, request=request)

    def request(self, method, url, **kwargs):  # type: ignore[override]
        method = method.upper()
        path = urlparse(str(url)).path
        headers = dict(kwargs.get("headers") or {})
        header_mode = headers.get("X-Razbor-Profile-Mode")
        mode: ProfileMode = "fresh" if header_mode == "fresh" else ("demo" if header_mode == "demo" else self.default_mode)
        self._sync_profile_from_file(mode)

        # Чтение памяти и сессий — из локального состояния, как из localStorage.
        if method == "GET" and path == "/api/profile":
            return self._synthetic(method, str(url), self.profiles[mode].model_dump(mode="json"))
        if method == "GET" and path == "/api/sessions":
            items = [
                {
                    "session_id": session["session_id"],
                    "created_at": session["created_at"],
                    "stage": session["stage"],
                    "raw_query": session["raw_query"],
                }
                for session in (self.sessions[sid] for sid in reversed(self.session_order))
            ]
            return self._synthetic(method, str(url), {"items": items})
        if method == "GET" and SESSION_PATH_RE.match(path):
            session_id = SESSION_PATH_RE.match(path).group(1)  # type: ignore[union-attr]
            session = self.sessions.get(session_id)
            if session is None:
                return self._synthetic(method, str(url), {"detail": f"Сессия не найдена: {session_id}"}, 404)
            return self._synthetic(method, str(url), session)

        # Сброс памяти — локальная операция браузера.
        if method == "POST" and path == "/api/profile/reset":
            profile = _seed_profile(mode)
            self.profiles[mode] = _view(profile, mode)
            self._save_profile_to_file(mode)
            return self._synthetic(
                method,
                str(url),
                {
                    "profile": self.profiles[mode].model_dump(mode="json"),
                    "mode": mode,
                    "message": "Память сброшена в этом браузере.",
                },
            )

        # Импорт зеркала — тоже чисто клиентская операция: применяем присланный снимок.
        if method == "POST" and path == "/api/profile/import":
            body = kwargs.get("json") or {}
            snapshot = body.get("profile")
            if isinstance(snapshot, dict):
                self.profiles[mode] = ProfileView.model_validate(snapshot)
                self._save_profile_to_file(mode)
            return self._synthetic(
                method,
                str(url),
                {
                    "imported": True,
                    "mode": mode,
                    "message": "Память восстановлена из браузера.",
                    "profile": self.profiles[mode].model_dump(mode="json"),
                },
            )

        body = kwargs.get("json")
        if method == "DELETE" and body is None and path.startswith("/api/profile/"):
            body = {}
        if method in {"POST", "PATCH", "DELETE", "PUT"} and isinstance(body, dict):
            body = dict(body)
            body["profile"] = self.profiles[mode].model_dump(mode="json")
            match = SESSION_PATH_RE.match(path)
            if match:
                session_id = match.group(1)
                snapshot = self.sessions.get(session_id)
                if snapshot is not None and self._session_file_missing(session_id):
                    self.drop_session(session_id)
                    snapshot = None
                if snapshot is not None and path.endswith("/calibrate"):
                    body["session_snapshot"] = {
                        key: snapshot.get(key)
                        for key in ("raw_query", "initial_extraction", "calibration_schema", "llm", "profile_mode")
                    }
                elif snapshot is not None:
                    body["session_snapshot"] = snapshot
            kwargs["json"] = body

        response = super().request(method, url, **kwargs)
        if response.status_code < 400:
            try:
                data = response.json()
            except Exception:  # noqa: BLE001
                data = None
            if isinstance(data, dict):
                session = data.get("session")
                if path.endswith("/calibrate") and data.get("session_id"):
                    session = data
                if isinstance(session, dict) and session.get("session_id"):
                    self._store_session(session)
                profile = data.get("profile")
                if isinstance(profile, dict) and profile.get("schema_version"):
                    self.profiles[mode] = ProfileView.model_validate(profile)
                    self._save_profile_to_file(mode)
        return response


def _client(tmp_path, headers: dict[str, str] | None, mode: ProfileMode):
    with LocalStateClient(
        app,
        headers=headers,
        storage_dir=tmp_path,
        default_mode=mode,
    ) as test_client:
        yield test_client


@pytest.fixture(autouse=True)
def _demo_profile_for_direct_store():
    """Прямые вызовы профильных хелперов в тестах работают в демо-режиме."""
    token = store.use_profile_mode("demo")
    yield
    store.reset_profile_mode(token)


@pytest.fixture()
def client(tmp_path):
    # Большинство сценариев исторически проверяют насыщенный тестовый профиль:
    # демо-режим остаётся внутренним инструментом тестов, продукт по умолчанию — fresh.
    yield from _client(tmp_path, {"X-Razbor-Profile-Mode": "demo"}, "demo")


@pytest.fixture()
def plain_client(tmp_path):
    """Клиент без заголовка режима: проверяет продуктовый дефолт (fresh)."""
    yield from _client(tmp_path, None, "fresh")


CAREER_QUERY = (
    "Хочу уйти из найма и делать свой продукт, но третий год не могу начать. "
    "Кажется, что сейчас не тот момент, и я всегда нахожу причину подождать."
)

FAMILY_QUERY = (
    "Мать не хочет переезжать в пансионат, а я не могу с ней об этом говорить. "
    "Так вышло, что я всегда всё решаю за всех."
)
