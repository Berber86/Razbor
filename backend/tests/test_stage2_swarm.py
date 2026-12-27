"""Итерация 2: рой (Агент 2), зонды (Агент 3), детерминированные веса и итог диагностики."""

from __future__ import annotations

import pytest

from backend.app.schemas import SessionFile
from backend.app.services import weight_engine
from backend.tests.conftest import CAREER_QUERY

SLICES = (
    "root_reframing",
    "economics_and_resources",
    "strategy_and_mechanics",
    "risk_and_constraints",
    "cognitive_trap",
    "hidden_payoff",
)


def _prepare(client, query: str = CAREER_QUERY) -> dict:
    """Шаг 1 целиком: старт + калибровка (skip — быстрее и без открытых ответов)."""
    started = client.post("/api/session/start", json={"query": query})
    assert started.status_code == 200, started.text
    started_payload = started.json()
    calibrated = client.post(
        f"/api/session/{started_payload['session_id']}/calibrate",
        json={"selected_chips": {}, "optional_answers": {}, "skipped": True},
    )
    assert calibrated.status_code == 200, calibrated.text
    return calibrated.json()


def _init_swarm(client, session_id: str, count: int | None = None) -> dict:
    payload = {"hypotheses_count": count} if count else {}
    response = client.post(f"/api/session/{session_id}/swarm/init", json=payload)
    assert response.status_code == 200, response.text
    return response.json()


def _answer(client, session_id: str, option_ids: list[str], free_text: str = "") -> dict:
    response = client.post(
        f"/api/session/{session_id}/probe",
        json={"option_ids": option_ids, "free_text": free_text, "nothing_fits": False},
    )
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.parametrize("count", [6, 12, 18])
def test_swarm_init_builds_exactly_n_hypotheses(client, count):
    session = _prepare(client)
    payload = _init_swarm(client, session["session_id"], count)

    swarm = payload["hypotheses_swarm"]
    assert payload["hypotheses_count"] == count
    assert len(swarm) == count
    assert [h["id"] for h in swarm] == [f"H{i:02d}" for i in range(1, count + 1)]

    # квот нет: категории могут быть пустыми, но других значений и дублей быть не должно
    assert {h["slice"] for h in swarm} <= set(SLICES)
    assert len({h["title"] for h in swarm}) == count

    assert all(h["status"] == "active" for h in swarm)
    # независимые вероятности: старт 25.5–57%, сумма к 1.0 не нормируется
    assert all(0.255 <= h["weight"] <= 0.57 for h in swarm)
    assert sum(h["weight"] for h in swarm) > 1.0
    limits = {6: (1, 2), 12: (2, 3), 18: (2, 4)}
    assert (payload["min_probes"], payload["max_probes"]) == limits[count]

    probe = payload["probe"]
    assert probe["step"] == 1
    assert probe["probe_type"] in {"provocation_cards", "direct_fork"}
    assert 3 <= len(probe["options"]) <= 4
    assert probe["target_hypothesis_ids"]
    assert set(probe["target_hypothesis_ids"]).issubset({h["id"] for h in swarm})


def test_swarm_init_defaults_to_12(client):
    session = _prepare(client)
    payload = _init_swarm(client, session["session_id"])
    assert payload["hypotheses_count"] == 12
    assert len(payload["hypotheses_swarm"]) == 12


def test_swarm_is_saved_in_session_file(client):
    session = _prepare(client)
    _init_swarm(client, session["session_id"], 6)
    stored = client.get(f"/api/session/{session['session_id']}").json()
    assert stored["stage"] == "swarm_ready"
    assert stored["hypotheses_count"] == 6
    assert len(stored["hypotheses_swarm"]) == 6
    assert stored["current_probe"]["step"] == 1
    steps = [event["step"] for event in stored["events"]]
    assert "swarm_generated" in steps
    assert "probe_created" in steps


def test_probe_answer_updates_weights_deterministically(client):
    session = _prepare(client)
    payload = _init_swarm(client, session["session_id"], 6)
    probe = payload["probe"]
    first_option = probe["options"][0]["id"]

    first = _answer(client, session["session_id"], [first_option])
    step = first["applied"]
    assert step["step"] == 1
    assert step["weight_updates"], "должны быть пересчёты весов"

    updated = {h["id"]: h for h in first["hypotheses_swarm"]}
    assert all(0.0 <= h["weight"] <= 1.0 for h in first["hypotheses_swarm"])
    assert step["weight_updates"], "затронутые гипотезы обязаны попасть в лог шага"
    for update in step["weight_updates"]:
        hypothesis = updated[update["hypothesis_id"]]
        assert hypothesis["previous_weight"] == pytest.approx(update["weight_before"], abs=1e-6)
        assert hypothesis["weight"] == pytest.approx(update["weight_after"], abs=1e-6)
        assert update["multiplier"] == weight_engine.VERDICT_MULTIPLIERS[update["verdict"]]

    # тот же ответ на том же пройденном пути даёт те же числа (детерминизм)
    session_two = _prepare(client)
    payload_two = _init_swarm(client, session_two["session_id"], 6)
    second = _answer(client, session_two["session_id"], [payload_two["probe"]["options"][0]["id"]])
    assert [h["weight"] for h in first["hypotheses_swarm"]] == [h["weight"] for h in second["hypotheses_swarm"]]


def test_funnel_stops_and_marks_winners(client):
    session = _prepare(client)
    payload = _init_swarm(client, session["session_id"], 6)
    session_id = session["session_id"]

    steps = 0
    current = payload.get("probe") or payload.get("next_probe")
    while current and steps < 10:
        steps += 1
        payload = _answer(client, session_id, [current["options"][0]["id"]])
        current = payload.get("next_probe")
        if payload.get("diagnosis_summary"):
            break

    assert payload["diagnosis_summary"] is not None
    summary = payload["diagnosis_summary"]
    assert summary["status"] in {"completed_early", "max_probes_reached"}
    assert summary["probes_used"] == len(payload["applied"]) or summary["probes_used"] <= payload["max_probes"]
    assert 1 <= summary["probes_used"] <= payload["max_probes"]
    assert summary["winner_ids"], "итог обязан перечислить подтверждённые факторы"
    # подтверждённых факторов может быть больше трёх и в разных срезах — Top-3 больше нет

    swarm = {h["id"]: h for h in payload["hypotheses_swarm"]}
    for winner_id in summary["winner_ids"]:
        assert swarm[winner_id]["status"] == "confirmed"
        assert swarm[winner_id]["weight"] >= weight_engine.CONFIRMED_THRESHOLD
    assert all(0 < h["weight"] < weight_engine.ELIMINATION_THRESHOLD for h in payload["hypotheses_swarm"]
               if h["status"] == "eliminated")

    stored = client.get(f"/api/session/{session_id}").json()
    assert stored["stage"] == "diagnosed"
    assert stored["diagnosis_summary"]["probes_used"] == summary["probes_used"]
    assert stored["probes_history"], "история зондов должна лежать в файле сессии"


def test_nothing_fits_is_model_miss_not_user_resistance(client):
    session = _prepare(client)
    initial = _init_swarm(client, session["session_id"], 6)
    session_id = session["session_id"]
    before = {h["id"]: h["weight"] for h in initial["hypotheses_swarm"]}

    response = client.post(
        f"/api/session/{session_id}/probe",
        json={"option_ids": [], "free_text": "", "nothing_fits": True},
    )
    assert response.status_code == 200, response.text
    data = response.json()

    assert data["diagnosis_summary"] is None, "нельзя останавливать воронку по «0 гипотез» после промаха модели"
    assert data["applied"]["model_miss"] is True
    assert data["next_probe"]["probe_type"] == "clarify_miss"
    # веса не тронуты: промах карточек — не вердикт по гипотезам и не сопротивление
    assert {h["id"]: h["weight"] for h in data["hypotheses_swarm"]} == before
    assert all(h["status"] != "eliminated" for h in data["hypotheses_swarm"])


def test_probe_rejects_unknown_option_and_empty_answer(client):
    session = _prepare(client)
    payload = _init_swarm(client, session["session_id"], 6)
    session_id = session["session_id"]

    unknown = client.post(
        f"/api/session/{session_id}/probe",
        json={"option_ids": ["no_such_option"], "free_text": "", "nothing_fits": False},
    )
    assert unknown.status_code == 422, unknown.text

    empty = client.post(f"/api/session/{session_id}/probe", json={})
    assert empty.status_code == 422, empty.text

    ok = client.post(
        f"/api/session/{session_id}/probe",
        json={"option_ids": [payload["probe"]["options"][1]["id"]], "free_text": "", "nothing_fits": False},
    )
    assert ok.status_code == 200, ok.text


def test_swarm_requires_final_context(client):
    started = client.post("/api/session/start", json={"query": CAREER_QUERY}).json()
    response = client.post(f"/api/session/{started['session_id']}/swarm/init", json={})
    assert response.status_code == 409
    assert "контекст" in response.json()["detail"].lower()


def test_probe_endpoint_carries_snapshot_for_serverless(client):
    session = _prepare(client)
    payload = _init_swarm(client, session["session_id"], 6)
    session_id = session["session_id"]

    snapshot = client.get(f"/api/session/{session_id}").json()
    (client.sessions_dir / f"{session_id}.json").unlink()

    response = client.post(
        f"/api/session/{session_id}/probe",
        json={
            "option_ids": [payload["probe"]["options"][0]["id"]],
            "free_text": "",
            "nothing_fits": False,
            "session_snapshot": snapshot,
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["stage"] in {"probing", "diagnosed"}
    assert body["applied"]["step"] == 1
    restored = SessionFile.model_validate_json((client.sessions_dir / f"{session_id}.json").read_text(encoding="utf-8"))
    assert restored.session_id == session_id
    assert len(restored.probes_history) == 1
    assert (client.sessions_dir / f"{session_id}.json").exists()


def test_probe_limits_are_exposed_in_health(client):
    payload = client.get("/api/health").json()
    assert payload["hypotheses_counts"] == [6, 12, 18]
    assert payload["default_hypotheses_count"] == 12
    assert payload["probe_limits"]["6"] == [1, 2]
    assert payload["probe_limits"]["12"] == [2, 3]
    assert payload["probe_limits"]["18"] == [2, 4]


def test_weight_engine_eliminates_below_threshold():
    drafts = [
        {"slice": SLICES[i % len(SLICES)], "title": f"Версия {i}", "description": "Проверяемая гипотеза для теста весов.",
         "initial_priority": 5, "profile_anchor": None}
        for i in range(6)
    ]
    from backend.app.schemas import SwarmHypothesisDraft

    swarm = weight_engine.build_swarm([SwarmHypothesisDraft(**d) for d in drafts], 6)
    # жёсткое опровержение опускает эти факторы ниже абсолютного порога 0.20 — их отсекает
    verdicts = {h.id: "refute_hard" for h in swarm[:3]}
    swarm, updates = weight_engine.apply_verdicts(swarm, verdicts, 6)
    eliminated = [h for h in swarm if h.status == "eliminated"]
    assert len(eliminated) == 3
    assert all(0 < h.weight < weight_engine.ELIMINATION_THRESHOLD for h in eliminated)
    assert all(h.status == "active" for h in swarm[3:])
    assert all(u.eliminated == (u.hypothesis_id in {h.id for h in eliminated}) for u in updates)


def test_weight_engine_stop_rules_by_count():
    from backend.app.schemas import SwarmHypothesisDraft

    for count, (min_probes, max_probes) in ((6, (1, 2)), (12, (2, 3)), (18, (2, 4))):
        drafts = [
            SwarmHypothesisDraft(
                slice=SLICES[index % len(SLICES)],
                title=f"Версия {index}",
                description="Гипотеза для проверки правил остановки воронки.",
                initial_priority=5 + (index % 5),
            )
            for index in range(count)
        ]
        swarm = weight_engine.build_swarm(drafts, count)
        assert weight_engine.probe_limits(count) == (min_probes, max_probes)
        # сценарий: один фактор подтверждён, в зоне неопределённости осталось не больше двух
        for hypothesis in swarm:
            hypothesis.weight = 0.1
            hypothesis.status = "eliminated"
        swarm[0].weight, swarm[0].status = 0.9, "confirmed"
        swarm[1].weight, swarm[1].status = 0.5, "active"
        swarm[2].weight, swarm[2].status = 0.3, "active"
        stop, _, _ = weight_engine.stop_decision(count, min_probes - 1, swarm)
        assert stop is False, "до минимума зондов воронка не останавливается"
        stop, status, reason = weight_engine.stop_decision(count, min_probes, swarm)
        if min_probes == max_probes:
            assert stop is True and status == "max_probes_reached" and reason
        else:
            assert stop is True and status == "completed_early" and reason
            # без подтверждённого фактора радар не считается сошедшимся
            swarm[0].weight, swarm[0].status = 0.6, "active"
            assert weight_engine.stop_decision(count, min_probes, swarm)[0] is False
            swarm[0].weight, swarm[0].status = 0.9, "confirmed"
        stop, status, _ = weight_engine.stop_decision(count, max_probes, swarm)
        assert stop is True and status == "max_probes_reached"


def test_llm_time_budget_is_170_and_fits_function_limit():
    """Ожидание LLM — 170 с на запрос; Vercel-функция живёт 180 с, остаётся запас на ошибку."""
    from backend.app import config

    assert config.llm_timeout_seconds() == 170
    assert config.llm_timeout_seconds() < 180
    # без точечных override все агенты используют общий бюджет запроса
    assert config.agent2_timeout_seconds() == 170
    assert config.agent3_timeout_seconds() == 170
    assert config.agent6_timeout_seconds() == 170
