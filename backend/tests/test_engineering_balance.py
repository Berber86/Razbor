"""Шаг 3/3: фильтр реальности и трёхфазный Блок 05 вместо рывка за 48 часов."""

from __future__ import annotations

from backend.app import store
from backend.app.schemas import FinalContextPayload
from backend.app.services import prompts
from backend.tests.conftest import CAREER_QUERY
from backend.tests.test_final_fix import _pass_funnel, _start


def _diagnose_twelve(client) -> str:
    session_id, _ = _start(client)
    _pass_funnel(client, session_id, "Показал прототип 30 компаниям: 3 платят")
    started = client.post(f"/api/session/{session_id}/swarm/init", json={"hypotheses_count": 12})
    assert started.status_code == 200, started.text
    probe = started.json()["probe"]
    for _ in range(8):
        answered = client.post(
            f"/api/session/{session_id}/probe",
            json={"option_ids": [probe["options"][0]["id"]], "free_text": "", "nothing_fits": False},
        )
        assert answered.status_code == 200, answered.text
        state = answered.json()
        if state["diagnosis_summary"]:
            return session_id
        probe = state["next_probe"]
        assert probe is not None
    raise AssertionError("воронка зондов не остановилась")


def test_agent4_and_agent5_prompts_do_not_pathologize_rational_caution():
    dossier = prompts.agent4_system_prompt("dossier")
    memory = prompts.agent5_system_prompt()

    assert "ты не прокурор" in dossier.lower()
    assert "рациональный риск-менеджмент" in dossier
    assert "сними её" in dossier or "сними ложную вину" in dossier
    assert "только при реально доказанном искажении" in dossier

    assert "ты не прокурор" in memory.lower()
    assert "только в `life_nuances`" in memory
    assert "`traits_and_cognitive` запрещено" in memory
    assert "`contradictions_and_defenses` запрещено" in memory


def test_dossier_and_route_prompts_expose_assets_as_leverage_foundation(client):
    created = client.post(
        "/api/profile/assets",
        json={
            "category": "skill",
            "asset": "Проектирует мульти-агентные ИИ-системы",
            "leverage_potential": "Собрать пилот без подрядчика",
            "evidence": "Две системы в проде",
            "confidence": 0.8,
        },
    )
    assert created.status_code == 200, created.text
    started = client.post("/api/session/start", json={"query": CAREER_QUERY}).json()
    calibrated = client.post(
        f"/api/session/{started['session_id']}/calibrate",
        json={"selected_chips": {}, "optional_answers": {}, "skipped": True},
    ).json()
    context = FinalContextPayload.model_validate(calibrated["final_context_payload"])
    profile = store.load_profile()
    asset = profile.assets_and_superpowers[0].asset

    dossier_prompt = prompts.agent4_dossier_user_prompt(context, profile, [], [], None)
    route_prompt = prompts.strategy_architect_user_prompt(context, profile, [], None)
    for prompt in (dossier_prompt, route_prompt):
        assert "АКТИВЫ И СУПЕРСИЛЫ" in prompt
        assert asset[:40] in prompt
    assert "Стоп-лист → Фаза 0" in dossier_prompt
    assert "Фазу 0" in route_prompt and "Фазу 1" in route_prompt


def test_twelve_hypotheses_fill_all_slices_and_dossier_has_phased_roadmap(client):
    created = client.post(
        "/api/profile/assets",
        json={
            "category": "traction",
            "asset": "Собрал 4 платящих пилота на ИИ-автоматизацию",
            "leverage_potential": "Превратить пилоты в контракты до увольнения",
            "evidence": "4 пилота, 2 предоплаты",
            "confidence": 0.8,
        },
    )
    assert created.status_code == 200, created.text

    session_id = _diagnose_twelve(client)
    state = client.get(f"/api/session/{session_id}").json()
    slices = {item["slice"] for item in state["hypotheses_swarm"]}
    assert slices == {
        "root_reframing",
        "economics_and_resources",
        "strategy_and_mechanics",
        "risk_and_constraints",
        "cognitive_trap",
        "hidden_payoff",
    }

    routes = client.post(f"/api/session/{session_id}/routes/generate", json={})
    assert routes.status_code == 200, routes.text
    route_payloads = routes.json()["strategy_space"]["routes"]
    for route in route_payloads:
        assert "Фаза 0" in route["core_mechanism"] and "Фаза 1" in route["core_mechanism"]
    assert any("Собрал 4 платящих пилота" in route["core_mechanism"] for route in route_payloads)
    assert client.post(
        f"/api/session/{session_id}/routes/select",
        json={"route_id": "R2", "user_note": "Сначала малый обратимый шаг"},
    ).status_code == 200
    generated = client.post(f"/api/session/{session_id}/dossier/generate", json={})
    assert generated.status_code == 200, generated.text
    leverage = next(item for item in generated.json()["dossier"]["blocks"] if item["id"] == "leverage_action")
    content = leverage["content"]

    labels = ["Стоп-лист", "Фаза 0", "Порог перехода", "Фаза 1", "Первый открывающий шаг"]
    positions = [content.index(label) for label in labels]
    assert positions == sorted(positions)
    assert "Критерий срыва" in content and "Цена бездействия" in content
    assert "Собрал 4 платящих пилота" in content
    assert "за 48 часов" not in leverage["title"]
    assert "за 48 часов" not in content.lower()
