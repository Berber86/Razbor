"""Шаг 2/3: пространство решений между роем и досье, без скрытых заглушек."""

from __future__ import annotations

from backend.app import store
from backend.app.services import prompts
from backend.tests.conftest import CAREER_QUERY


def _diagnose(client) -> tuple[str, dict]:
    started = client.post("/api/session/start", json={"query": CAREER_QUERY}).json()
    session_id = started["session_id"]
    calibrated = client.post(
        f"/api/session/{session_id}/calibrate",
        json={"selected_chips": {}, "optional_answers": {}, "skipped": True},
    ).json()
    initial = client.post(f"/api/session/{session_id}/swarm/init", json={"hypotheses_count": 6}).json()
    probe = initial["probe"]
    snapshot = {
        **calibrated,
        "hypotheses_count": 6,
        "hypotheses_swarm": initial["hypotheses_swarm"],
        "stage": initial["stage"],
        "current_probe": probe,
        "probes_history": [],
    }
    for _ in range(6):
        answered = client.post(
            f"/api/session/{session_id}/probe",
            json={"option_ids": [probe["options"][0]["id"]], "free_text": "", "nothing_fits": False},
        ).json()
        snapshot = {
            **snapshot,
            "hypotheses_swarm": answered["hypotheses_swarm"],
            "probes_history": snapshot["probes_history"] + [answered["applied"]],
            "current_probe": answered["next_probe"],
            "diagnosis_summary": answered["diagnosis_summary"],
            "stage": answered["stage"],
        }
        if answered["diagnosis_summary"]:
            return session_id, snapshot
        probe = answered["next_probe"]
    raise AssertionError("воронка не остановилась за 6 зондов")


def test_routes_cannot_start_before_diagnosis(client):
    started = client.post("/api/session/start", json={"query": CAREER_QUERY}).json()
    session_id = started["session_id"]
    response = client.post(f"/api/session/{session_id}/routes/generate", json={})
    assert response.status_code == 409
    assert "ворон" in response.json()["detail"].lower()


def test_routes_generate_and_select_gate_dossier(client):
    session_id, snapshot = _diagnose(client)
    diagnosed = store.load_session(session_id)
    assert diagnosed.strategy_space is not None
    assert diagnosed.strategy_space.status == "pending"
    assert diagnosed.strategy_space.routes == []
    generated = client.post(
        f"/api/session/{session_id}/routes/generate",
        json={"session_snapshot": snapshot},
    )
    assert generated.status_code == 200, generated.text
    body = generated.json()
    space = body["strategy_space"]
    assert body["stage"] == "routes_ready"
    assert space["status"] == "ready"
    assert 2 <= len(space["routes"]) <= 3
    assert space["hard_constraints_summary"], "жёсткие ограничения не могут быть пустыми"
    ids = [route["id"] for route in space["routes"]]
    assert len(ids) == len(set(ids))
    assert all(route["title"] and route["core_mechanism"] for route in space["routes"])
    assert all(
        route["feasibility_verdict"] in {"viable_now", "requires_blocker_zero", "high_tail_risk"}
        for route in space["routes"]
    )
    # маршруты — разные ставки, а не косметические редакции
    assert len({route["core_mechanism"] for route in space["routes"]}) == len(space["routes"])

    blocked = client.post(f"/api/session/{session_id}/dossier/generate", json={})
    assert blocked.status_code == 409
    assert "маршрут" in blocked.json()["detail"].lower()

    selected = client.post(
        f"/api/session/{session_id}/routes/select",
        json={"route_id": "R2", "user_note": "Начать с локального шага, без резкого разрыва"},
    )
    assert selected.status_code == 200, selected.text
    selected_space = selected.json()["strategy_space"]
    assert selected.json()["stage"] == "routes_selected"
    assert selected_space["status"] == "selected"
    assert selected_space["selected_route_id"] == "R2"
    assert "локального" in selected_space["user_route_note"]

    dossier = client.post(f"/api/session/{session_id}/dossier/generate", json={})
    assert dossier.status_code == 200, dossier.text
    assert dossier.json()["stage"] == "dossier_ready"
    leverage = next(block for block in dossier.json()["dossier"]["blocks"] if block["id"] == "leverage_action")
    selected_title = next(route["title"] for route in space["routes"] if route["id"] == "R2")
    assert "R2" in leverage["title"]
    assert selected_title[:80] in leverage["content"]
    assert "без резкого разрыва" in leverage["content"]
    stored = store.load_session(session_id)
    assert stored.strategy_space is not None
    assert stored.strategy_space.selected_route_id == "R2"


def test_unknown_route_is_rejected(client):
    session_id, snapshot = _diagnose(client)
    assert client.post(
        f"/api/session/{session_id}/routes/generate", json={"session_snapshot": snapshot}
    ).status_code == 200
    response = client.post(f"/api/session/{session_id}/routes/select", json={"route_id": "R1"})
    assert response.status_code in {200, 404}
    if response.status_code == 200:
        # R1 существует в mock-пространстве; неизвестным может быть только R4, но Literal его не пропустит
        invalid = client.post(f"/api/session/{session_id}/routes/select", json={"route_id": "R4"})
        assert invalid.status_code == 422


def test_dossier_prompt_contains_selected_route_contract(client):
    session_id, snapshot = _diagnose(client)
    generated = client.post(
        f"/api/session/{session_id}/routes/generate", json={"session_snapshot": snapshot}
    ).json()
    route = generated["strategy_space"]["routes"][1]
    selected = client.post(
        f"/api/session/{session_id}/routes/select",
        json={"route_id": route["id"], "user_note": "Цена ошибки важнее скорости"},
    ).json()
    space = selected["strategy_space"]
    stored = store.load_session(session_id)
    prompt = prompts.agent4_dossier_user_prompt(
        stored.final_context_payload,
        store.load_profile(),
        stored.hypotheses_swarm,
        stored.probes_history,
        stored.diagnosis_summary,
        funnel=stored.paradox_funnel,
        strategy_space=stored.strategy_space,
    )
    assert route["title"] in prompt
    assert space["selected_route_id"] in prompt
    assert "Цена ошибки важнее скорости" in prompt
    assert "ВЫБРАННЫЙ МАРШРУТ" in prompt
