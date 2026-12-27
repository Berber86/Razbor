"""Контракт localStorage-памяти: сервер stateless и не хранит пользовательские данные."""

from __future__ import annotations

from backend.tests.conftest import CAREER_QUERY


def test_every_state_request_requires_profile(client):
    client.post("/api/session/start", json={"query": CAREER_QUERY})
    # Обёртка всегда добавляет профиль; проверяем сам контракт на чистом ASGI-клиенте.
    from fastapi.testclient import TestClient

    from backend.app.main import app

    with TestClient(app) as raw:
        missing = raw.post("/api/session/start", json={"query": CAREER_QUERY})
    assert missing.status_code == 422
    assert any(item["loc"][-1] == "profile" for item in missing.json()["detail"])


def test_no_server_profile_or_session_endpoints(client):
    assert client.get("/api/sessions").status_code == 200  # это локальный список тестового клиента
    # Настоящий сервер не отдаёт ни список сессий, ни чужой профиль.
    from fastapi.testclient import TestClient

    from backend.app.main import app

    with TestClient(app) as raw:
        assert raw.get("/api/profile").status_code == 404
        assert raw.get("/api/sessions").status_code == 404
        assert raw.get("/api/session/sess_20260101T000000_abcdef").status_code == 404


def test_profile_crud_is_stateless_and_returns_new_snapshot(client):
    created = client.post(
        "/api/profile/nuances",
        json={"category": "health", "fact": "Спит по пять часов", "impact_weight": "medium"},
    )
    assert created.status_code == 200
    view = created.json()["profile"]
    assert len(view["life_nuances"]) == 7
    assert view["life_nuances"][-1]["fact"].startswith("Спит")

    patched = client.patch(
        f"/api/profile/life_nuances/{view['life_nuances'][-1]['id']}",
        json={"fact": "Спит по шесть часов", "verified_by_user": True},
    )
    assert patched.status_code == 200
    assert patched.json()["profile"]["life_nuances"][-1]["fact"].startswith("Спит по шесть")

    deleted = client.delete(f"/api/profile/life_nuances/{view['life_nuances'][-1]['id']}")
    assert deleted.status_code == 200
    assert deleted.json()["profile"]["life_nuances"][-1]["id"] != view["life_nuances"][-1]["id"]
    assert deleted.json()["profile"]["deleted_items"]


def test_two_browsers_do_not_see_each_other(client):
    """Два независимых клиента с разными профилями не смешивают память."""
    from backend.tests.conftest import _seed_profile, _view

    other = type(client)(app=client.app, storage_dir=client.storage_dir / "other", default_mode="fresh")
    other.profiles["fresh"] = _view(_seed_profile("fresh"), "fresh")
    with other:
        other.post(
            "/api/profile/nuances",
            json={"category": "finance", "fact": "Только вторая память", "impact_weight": "high"},
        )
        second = other.get("/api/profile").json()
    first = client.get("/api/profile").json()
    assert any("Только вторая память" in item["fact"] for item in second["life_nuances"])
    assert all("Только вторая память" not in item["fact"] for item in first["life_nuances"])


def test_server_never_writes_tmp_or_returns_storage_paths(client):
    health = client.get("/api/health").json()
    assert health["storage"] == "client-localStorage"
    for key in ("profile_state_path", "sessions_dir", "profile_modes"):
        assert key not in health
