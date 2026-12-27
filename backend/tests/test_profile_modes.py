"""Память хранится в localStorage клиента: сервер не имеет глобального профиля.

Режимы demo/fresh остаются двумя независимыми клиентскими наборами памяти.
"""

from __future__ import annotations

from backend.tests.conftest import CAREER_QUERY

LAYERS = (
    "traits_and_cognitive",
    "life_nuances",
    "contradictions_and_defenses",
    "blind_spots",
    "assets_and_superpowers",
)

FRESH = {"X-Razbor-Profile-Mode": "fresh"}
DEMO = {"X-Razbor-Profile-Mode": "demo"}


def _layers(view: dict) -> dict[str, int]:
    return {layer: len(view[layer]) for layer in LAYERS}


def test_default_mode_is_fresh_with_empty_memory(plain_client):
    """Продуктовый дефолт — личная пустая память, без демо-фактов и заголовка режима."""
    health = plain_client.get("/api/health").json()
    assert health["storage"] == "client-localStorage"
    view = plain_client.get("/api/profile").json()
    assert view["mode"] == "fresh"
    assert view["user_id"].startswith("u_local_")
    assert _layers(view) == {layer: 0 for layer in LAYERS}


def test_demo_mode_header_has_seed_facts(client):
    """Демо-профиль остаётся внутренним тестовым режимом и доступен только явным заголовком."""
    view = client.get("/api/profile", headers=DEMO).json()
    assert view["mode"] == "demo"
    assert view["user_id"] == "u_test_001"
    counts = _layers(view)
    assert all(counts[layer] > 0 for layer in LAYERS if layer != "assets_and_superpowers")
    assert counts["assets_and_superpowers"] == 0


def test_fresh_mode_has_empty_memory(client):
    view = client.get("/api/profile", headers=FRESH).json()
    assert view["mode"] == "fresh"
    assert view["user_id"].startswith("u_local_")
    assert _layers(view) == {layer: 0 for layer in LAYERS}
    # демо-профиль не пострадал
    demo = client.get("/api/profile", headers=DEMO).json()
    assert demo["user_id"] == "u_test_001"
    assert len(demo["life_nuances"]) > 0


def test_health_has_no_server_side_profile_or_sessions(client):
    health = client.get("/api/health").json()
    assert health["storage"] == "client-localStorage"
    for forbidden in ("profile_modes", "profile_state_path", "sessions_dir", "profile_user_id"):
        assert forbidden not in health


def test_unknown_mode_header_falls_back_to_fresh(plain_client):
    view = plain_client.get("/api/profile", headers={"X-Razbor-Profile-Mode": "banana"}).json()
    assert view["mode"] == "fresh"
    assert view["user_id"].startswith("u_local_")


def test_start_session_uses_profile_from_request(client):
    started = client.post("/api/session/start", json={"query": CAREER_QUERY}, headers=DEMO).json()
    assert started["profile_mode"] == "demo"
    assert started["profile_summary"]["traits_count"] > 0
    assert started["profile_summary"]["current_facts_count"] > 0
    assert started["initial_extraction"]["known_from_profile"]
    assert started["session"]["profile_mode"] == "demo"


def test_manual_fact_written_to_fresh_profile_only(client):
    created = client.post(
        "/api/profile/nuances",
        json={"category": "finance", "fact": "Резерв на два месяца расходов", "impact_weight": "high"},
        headers=FRESH,
    )
    assert created.status_code == 200
    new_id = created.json()["item_id"]
    assert created.json()["profile"]["mode"] == "fresh"
    assert [item["id"] for item in created.json()["profile"]["life_nuances"]] == [new_id]

    demo = client.get("/api/profile", headers=DEMO).json()
    assert len(demo["life_nuances"]) == 6
    assert all("Резерв на два месяца" not in item["fact"] for item in demo["life_nuances"])
    fresh = client.get("/api/profile", headers=FRESH).json()
    assert [item["id"] for item in fresh["life_nuances"]] == [new_id]


def test_reset_fresh_profile_clears_local_memory(client):
    client.post(
        "/api/profile/nuances",
        json={"category": "health", "fact": "Спит по пять часов", "impact_weight": "medium"},
        headers=FRESH,
    )
    reset = client.post("/api/profile/reset", headers=FRESH)
    assert reset.status_code == 200
    body = reset.json()
    assert body["mode"] == "fresh"
    assert _layers(body["profile"]) == {layer: 0 for layer in LAYERS}
    assert "браузере" in body["message"]


def test_reset_demo_profile_restores_seed(client):
    demo = client.get("/api/profile").json()
    victim = demo["life_nuances"][0]["id"]
    assert client.delete(f"/api/profile/life_nuances/{victim}").status_code == 200
    assert victim not in {item["id"] for item in client.get("/api/profile").json()["life_nuances"]}
    reset = client.post("/api/profile/reset")
    assert reset.status_code == 200
    assert reset.json()["mode"] == "demo"
    assert victim in {item["id"] for item in reset.json()["profile"]["life_nuances"]}


def test_demo_profile_untouched_by_fresh_edit(client):
    before = client.get("/api/profile", headers=DEMO).json()
    created = client.post(
        "/api/profile/nuances",
        json={"category": "career", "fact": "Тестовый факт чистого режима", "impact_weight": "low"},
        headers=FRESH,
    )
    assert created.status_code == 200
    assert client.get("/api/profile", headers=DEMO).json() == before


def _fresh_dossier_session(client) -> str:
    """Полный прогон в чистом профиле: старт → зонды → досье → реакции."""
    started = client.post("/api/session/start", json={"query": CAREER_QUERY}, headers=FRESH).json()
    session_id = started["session_id"]
    client.post(
        f"/api/session/{session_id}/calibrate",
        json={"selected_chips": {}, "optional_answers": {}, "skipped": True},
        headers=FRESH,
    )
    initial = client.post(
        f"/api/session/{session_id}/swarm/init", json={"hypotheses_count": 6}, headers=FRESH
    ).json()
    probe = initial["probe"]
    for _ in range(6):
        data = client.post(
            f"/api/session/{session_id}/probe",
            json={"option_ids": [probe["options"][0]["id"]], "free_text": "", "nothing_fits": False},
            headers=FRESH,
        ).json()
        if data["diagnosis_summary"]:
            break
        probe = data["next_probe"]
    else:
        raise AssertionError("воронка не остановилась за 6 зондов")

    client.post(f"/api/session/{session_id}/dossier/generate", json={}, headers=FRESH)
    client.post(
        f"/api/session/{session_id}/dossier/block/verdict/react", json={"action": "hit"}, headers=FRESH
    )
    client.post(
        f"/api/session/{session_id}/dossier/block/self_deception/react",
        json={"action": "challenge", "user_note": "Нет, я пробовал трижды, каждый раз откатывался"},
        headers=FRESH,
    )
    return session_id


def test_consolidation_in_fresh_mode_does_not_touch_demo(client):
    session_id = _fresh_dossier_session(client)
    demo_before = client.get("/api/profile", headers=DEMO).json()

    response = client.post(f"/api/session/{session_id}/memory/consolidate", json={}, headers=FRESH)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["profile"]["mode"] == "fresh"
    assert body["consolidation"]["status"] == "applied"
    assert body["consolidation"]["applied_diff"], "чистый профиль должен получить хотя бы один паттерн"
    assert len(body["profile"]["traits_and_cognitive"]) >= 1

    assert client.get("/api/profile", headers=DEMO).json() == demo_before
