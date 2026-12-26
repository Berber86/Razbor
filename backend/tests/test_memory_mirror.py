"""Зеркало памяти в браузере: сервер потерял /tmp — клиент возвращает профиль через /profile/import."""

from __future__ import annotations

LAYERS = ("traits_and_cognitive", "life_nuances", "contradictions_and_defenses", "blind_spots")

FRESH = {"X-Razbor-Profile-Mode": "fresh"}
DEMO = {"X-Razbor-Profile-Mode": "demo"}


def _layers(view: dict) -> dict[str, int]:
    return {layer: len(view[layer]) for layer in LAYERS}


def test_import_restores_empty_fresh_profile(client):
    snapshot = client.get("/api/profile").json()  # демо-снимок играет роль браузерного зеркала
    assert all(count > 0 for count in _layers(snapshot).values())

    client.get("/api/profile", headers=FRESH)  # инстанс стартовал с пустым /tmp
    response = client.post(
        "/api/profile/import",
        json={"profile": snapshot, "mode": "fresh"},
        headers=FRESH,
    )
    assert response.status_code == 200
    body = response.json()
    assert body["imported"] is True
    assert body["mode"] == "fresh"
    assert "восстановлена" in body["message"]
    assert _layers(body["profile"]) == _layers(snapshot)
    assert body["profile"]["user_id"] == snapshot["user_id"]

    health = client.get("/api/health", headers=FRESH).json()
    assert health["profile_modes"]["fresh"]["traits_count"] > 0
    assert health["profile_modes"]["fresh"]["current_facts_count"] > 0


def test_import_keeps_existing_memory(client):
    before = client.get("/api/profile").json()
    payload = dict(before)
    payload["note"] = "подменённая заметка из браузера"
    response = client.post("/api/profile/import", json={"profile": payload, "mode": "demo"})
    assert response.status_code == 200
    body = response.json()
    assert body["imported"] is False
    assert "не применялся" in body["message"]
    assert body["profile"]["note"] == before["note"]
    assert _layers(body["profile"]) == _layers(before)


def test_force_import_overwrites_demo(client):
    before = client.get("/api/profile").json()
    payload = dict(before)
    payload["note"] = "снимок из браузера"
    response = client.post(
        "/api/profile/import",
        json={"profile": payload, "mode": "demo", "force": True},
        headers=DEMO,
    )
    assert response.status_code == 200
    body = response.json()
    assert body["imported"] is True
    assert body["profile"]["note"] == "снимок из браузера"


def test_import_rejects_unknown_fields(client):
    snapshot = client.get("/api/profile").json()
    response = client.post(
        "/api/profile/import",
        json={"profile": snapshot, "mode": "fresh", "extra": "nope"},
        headers=FRESH,
    )
    assert response.status_code == 422


def test_import_ignores_empty_snapshot(client):
    empty = client.get("/api/profile", headers=FRESH).json()
    response = client.post("/api/profile/import", json={"profile": empty, "mode": "fresh"}, headers=FRESH)
    assert response.status_code == 200
    body = response.json()
    assert body["imported"] is False
    assert "нечего" in body["message"]


def test_import_keeps_tombstones(client):
    client.post(
        "/api/profile/nuances",
        json={"category": "health", "fact": "Спит по пять часов", "impact_weight": "medium"},
        headers=FRESH,
    )
    view = client.get("/api/profile", headers=FRESH).json()
    victim = view["life_nuances"][0]["id"]
    deleted = client.delete(f"/api/profile/life_nuances/{victim}", headers=FRESH)
    assert deleted.status_code == 200
    snapshot = client.get("/api/profile", headers=FRESH).json()
    assert [item["item_id"] for item in snapshot["deleted_items"]] == [victim]

    client.post("/api/profile/reset", headers=FRESH)  # холодный старт: памяти нет
    response = client.post("/api/profile/import", json={"profile": snapshot, "mode": "fresh"}, headers=FRESH)
    assert response.status_code == 200
    body = response.json()
    assert body["imported"] is True
    assert [item["item_id"] for item in body["profile"]["deleted_items"]] == [victim]
