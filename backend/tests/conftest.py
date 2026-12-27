from __future__ import annotations

import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from backend.app import config, store  # noqa: E402
from backend.app.main import app  # noqa: E402


def _client(tmp_path, monkeypatch, headers: dict[str, str] | None):
    """Изолирует логи сессий и профиль во временной папке и фиксирует режим мок-LLM.

    Профиль стал изменяемым (Итерация 4): тесты не должны трогать data/user_profile.json,
    иначе «Рентген профиля» и Агент 5 меняли бы репозиторий.
    """
    sessions_dir = tmp_path / "sessions"
    sessions_dir.mkdir(parents=True, exist_ok=True)
    profile_state = tmp_path / "user_profile.json"
    profile_state.write_text((REPO_ROOT / "data" / "user_profile.json").read_text(encoding="utf-8"), encoding="utf-8")
    monkeypatch.setattr(config, "SESSIONS_DIR", sessions_dir)
    monkeypatch.setattr(config, "PROFILE_STATE_PATH", profile_state)
    monkeypatch.setenv("USE_MOCK_LLM", "true")
    fresh_profile_state = tmp_path / "user_profile_fresh.json"
    monkeypatch.delenv("RAZBOR_FRESH_PROFILE_STATE_PATH", raising=False)
    with TestClient(app, headers=headers) as test_client:
        test_client.sessions_dir = sessions_dir  # type: ignore[attr-defined]
        test_client.profile_state = profile_state  # type: ignore[attr-defined]
        test_client.fresh_profile_state = fresh_profile_state  # type: ignore[attr-defined]
        yield test_client


@pytest.fixture(autouse=True)
def _demo_profile_for_direct_store():
    """Прямые вызовы store.load_profile() в тестах видят насыщенный демо-профиль.

    API-запросы всё равно проходят через middleware и получают режим из заголовка;
    продуктовый дефолт fresh проверяется отдельным plain_client.
    """
    token = store.use_profile_mode("demo")
    yield
    store.reset_profile_mode(token)


@pytest.fixture()
def client(tmp_path, monkeypatch):
    # Большинство сценариев исторически проверяют насыщенный тестовый профиль:
    # демо-режим остаётся внутренним инструментом тестов, продукт по умолчанию — fresh.
    yield from _client(tmp_path, monkeypatch, {"X-Razbor-Profile-Mode": "demo"})


@pytest.fixture()
def plain_client(tmp_path, monkeypatch):
    """Клиент без заголовка режима: проверяет продуктовый дефолт (fresh)."""
    yield from _client(tmp_path, monkeypatch, None)


CAREER_QUERY = (
    "Хочу уйти из найма и делать свой продукт, но третий год не могу начать. "
    "Кажется, что сейчас не тот момент, и я всегда нахожу причину подождать."
)

FAMILY_QUERY = (
    "Мать не хочет переезжать в пансионат, а я не могу с ней об этом говорить. "
    "Так вышло, что я всегда всё решаю за всех."
)
