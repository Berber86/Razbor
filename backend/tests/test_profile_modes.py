"""Два режима памяти: демо-профиль с тестовыми фактами и чистый лист нового пользователя."""

from __future__ import annotations

import json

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
    assert health["profile_mode"] == "fresh"
    view = plain_client.get("/api/profile").json()
    assert view["mode"] == "fresh"
    assert view["user_id"].startswith("u_new_")
    assert _layers(view) == {
        "traits_and_cognitive": 0,
        "life_nuances": 0,
        "contradictions_and_defenses": 0,
        "blind_spots": 0,
        "assets_and_superpowers": 0,
    }


def test_demo_mode_header_has_seed_facts(client):
    """Демо-профиль остаётся внутренним тестовым режимом и доступен только явным заголовком."""
    health = client.get("/api/health", headers=DEMO).json()
    assert health["profile_mode"] == "demo"
    view = client.get("/api/profile", headers=DEMO).json()
    assert view["mode"] == "demo"
    assert view["user_id"] == "u_test_001"
    counts = _layers(view)
    assert all(counts[layer] > 0 for layer in LAYERS if layer != "assets_and_superpowers")
    assert counts["assets_and_superpowers"] == 0


def test_fresh_mode_has_empty_memory(client):
    view = client.get("/api/profile", headers=FRESH).json()
    assert view["mode"] == "fresh"
    assert view["user_id"].startswith("u_new_")
    assert _layers(view) == {
        "traits_and_cognitive": 0,
        "life_nuances": 0,
        "contradictions_and_defenses": 0,
        "blind_spots": 0,
        "assets_and_superpowers": 0,
    }
    # демо-профиль не пострадал
    demo = client.get("/api/profile", headers=DEMO).json()
    assert demo["user_id"] == "u_test_001"
    assert len(demo["life_nuances"]) > 0


def test_modes_live_in_separate_files(client):
    client.get("/api/profile", headers=FRESH)
    assert client.fresh_profile_state.exists()
    fresh = json.loads(client.fresh_profile_state.read_text(encoding="utf-8"))
    assert fresh["user_id"].startswith("u_new_")
    assert fresh["traits_and_cognitive"] == [] and fresh["life_nuances"] == []
    assert fresh["assets_and_superpowers"] == []
    demo = json.loads(client.profile_state.read_text(encoding="utf-8"))
    assert demo["user_id"] == "u_test_001"
    assert client.profile_state != client.fresh_profile_state


def test_health_reports_both_modes(client):
    health = client.get("/api/health", headers=FRESH).json()
    assert health["profile_mode"] == "fresh"
    assert set(health["profile_modes"]) == {"demo", "fresh"}
    assert health["profile_modes"]["fresh"]["traits_count"] == 0
    assert health["profile_modes"]["demo"]["traits_count"] > 0


def test_unknown_mode_header_falls_back_to_fresh(client):
    view = client.get("/api/profile", headers={"X-Razbor-Profile-Mode": "banana"}).json()
    assert view["mode"] == "fresh"
    assert view["user_id"].startswith("u_new_")


def test_start_session_uses_fresh_profile(client):
    started = client.post("/api/session/start", json={"query": CAREER_QUERY}, headers=FRESH).json()
    assert started["profile_mode"] == "fresh"
    assert started["profile_summary"]["traits_count"] == 0
    assert started["profile_summary"]["current_facts_count"] == 0
    assert started["initial_extraction"]["known_from_profile"] == []
    session = client.get(f"/api/session/{started['session_id']}").json()
    assert session["profile_mode"] == "fresh"


def test_session_keeps_its_mode_without_header(client):
    started = client.post("/api/session/start", json={"query": CAREER_QUERY}, headers=FRESH).json()
    # дальше клиент «забыл» заголовок: сессия обязана остаться в чистом профиле
    calibrated = client.post(
        f"/api/session/{started['session_id']}/calibrate",
        json={"selected_chips": {}, "optional_answers": {}, "skipped": True},
    )
    assert calibrated.status_code == 200
    payload = calibrated.json()["final_context_payload"]
    assert payload["profile_facts_in_play"] == []
    assert calibrated.json()["profile_mode"] == "fresh"
    demo_facts = client.post(
        "/api/session/start", json={"query": CAREER_QUERY}, headers=DEMO
    ).json()["initial_extraction"]["known_from_profile"]
    assert demo_facts, "демо-сессия по-прежнему видит seed-факты"


def test_restore_from_snapshot_keeps_fresh_mode(client):
    started = client.post("/api/session/start", json={"query": CAREER_QUERY}, headers=FRESH).json()
    (client.sessions_dir / f"{started['session_id']}.json").unlink()
    snapshot = {
        "raw_query": started["raw_query"],
        "initial_extraction": started["initial_extraction"],
        "calibration_schema": started["calibration_schema"],
        "llm": started["llm"],
        "profile_mode": started["profile_mode"],
    }
    restored = client.post(
        f"/api/session/{started['session_id']}/calibrate",
        json={"selected_chips": {}, "optional_answers": {}, "skipped": True, "session_snapshot": snapshot},
    )
    assert restored.status_code == 200
    assert restored.json()["profile_mode"] == "fresh"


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
    assert fresh["life_nuances"][0]["fact"].startswith("Резерв")


def test_reset_fresh_profile_clears_memory(client):
    client.post(
        "/api/profile/nuances",
        json={"category": "health", "fact": "Спит по пять часов", "impact_weight": "medium"},
        headers=FRESH,
    )
    first_id = client.get("/api/profile", headers=FRESH).json()["user_id"]
    reset = client.post("/api/profile/reset", headers=FRESH)
    assert reset.status_code == 200
    body = reset.json()
    assert body["mode"] == "fresh"
    assert body["profile"]["user_id"] != first_id  # новый гость получает новую личность
    assert _layers(body["profile"]) == {
        "traits_and_cognitive": 0,
        "life_nuances": 0,
        "contradictions_and_defenses": 0,
        "blind_spots": 0,
        "assets_and_superpowers": 0,
    }
    assert "Чистый профиль" in body["message"]


def test_reset_demo_profile_restores_seed(client):
    demo = client.get("/api/profile").json()
    victim = demo["life_nuances"][0]["id"]
    assert client.delete(f"/api/profile/life_nuances/{victim}").status_code == 200
    assert victim not in {item["id"] for item in client.get("/api/profile").json()["life_nuances"]}
    reset = client.post("/api/profile/reset")
    assert reset.status_code == 200
    assert reset.json()["mode"] == "demo"
    assert victim in {item["id"] for item in reset.json()["profile"]["life_nuances"]}
    assert "seed" in reset.json()["message"]


def test_demo_profile_untouched_by_fresh_session(client):
    before = client.profile_state.read_text(encoding="utf-8")
    created = client.post(
        "/api/profile/nuances",
        json={"category": "career", "fact": "Тестовый факт чистого режима", "impact_weight": "low"},
        headers=FRESH,
    )
    assert created.status_code == 200
    assert client.profile_state.read_text(encoding="utf-8") == before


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
    demo_before = client.profile_state.read_text(encoding="utf-8")

    response = client.post(f"/api/session/{session_id}/memory/consolidate", json={}, headers=FRESH)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["profile"]["mode"] == "fresh"
    assert body["consolidation"]["status"] == "applied"
    assert body["consolidation"]["applied_diff"], "чистый профиль должен получить хотя бы один паттерн"
    assert len(body["profile"]["traits_and_cognitive"]) >= 1

    assert client.profile_state.read_text(encoding="utf-8") == demo_before
    demo = client.get("/api/profile", headers=DEMO).json()
    assert len(demo["traits_and_cognitive"]) == 5
    assert all("T6" != item["id"] for item in demo["traits_and_cognitive"])

    # сессия сама помнит режим: повтор без заголовка всё равно пишет в чистый профиль
    repeat = client.post(f"/api/session/{session_id}/memory/consolidate", json={})
    assert repeat.status_code == 200
    assert repeat.json()["profile"]["mode"] == "fresh"
    assert repeat.json()["consolidation"]["status"] == "cached"
