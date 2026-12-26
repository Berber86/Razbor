from __future__ import annotations

import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from backend.app import config  # noqa: E402
from backend.app.main import app  # noqa: E402


@pytest.fixture()
def client(tmp_path, monkeypatch):
    """Изолирует логи сессий и профиль во временной папке и жёстко фиксирует режим мок-LLM.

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
    with TestClient(app) as test_client:
        test_client.sessions_dir = sessions_dir  # type: ignore[attr-defined]
        test_client.profile_state = profile_state  # type: ignore[attr-defined]
        test_client.fresh_profile_state = fresh_profile_state  # type: ignore[attr-defined]
        yield test_client


CAREER_QUERY = (
    "Хочу уйти из найма и делать свой продукт, но третий год не могу начать. "
    "Кажется, что сейчас не тот момент, и я всегда нахожу причину подождать."
)

FAMILY_QUERY = (
    "Мать не хочет переезжать в пансионат, а я не могу с ней об этом говорить. "
    "Так вышло, что я всегда всё решаю за всех."
)
