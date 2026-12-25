"""Проверка Итерации 1: старт → калибровка → сохранение → инспекция + пропуск."""

from __future__ import annotations

import json

from backend.app import config
from backend.app.schemas import SessionFile
from backend.app.services import llm_client
from backend.tests.conftest import CAREER_QUERY, FAMILY_QUERY


def _start(client, query: str = CAREER_QUERY) -> dict:
    response = client.post("/api/session/start", json={"query": query})
    assert response.status_code == 200, response.text
    return response.json()


def _answer_all(client, started: dict, include_open: bool = True) -> dict:
    chips = {}
    for group in started["calibration_schema"]["chip_groups"]:
        chips[group["id"]] = [group["options"][0]["id"]]
    answers = {}
    if include_open:
        questions = started["calibration_schema"]["optional_questions"]
        answers[questions[0]["id"]] = "  Да, решил уйти в марте, просто жду повода.  "
    response = client.post(
        f"/api/session/{started['session_id']}/calibrate",
        json={"selected_chips": chips, "optional_answers": answers, "skipped": False},
    )
    assert response.status_code == 200, response.text
    return response.json()


def test_health_reports_mock_mode(client):
    payload = client.get("/api/health").json()
    assert payload["status"] == "ok"
    assert payload["llm_mode"] == "mock"
    assert payload["profile_loaded"] is True


def test_start_returns_analysis_and_calibration_contract(client):
    started = _start(client)

    assert started["session_id"].startswith("sess_")
    assert started["stage"] == "awaiting_calibration"
    extraction = started["initial_extraction"]
    schema = started["calibration_schema"]

    assert extraction["domain"]
    assert extraction["stuck_type"] in {
        "choice_between_options", "execution_stall", "no_clarity", "fear_block",
        "negotiation_conflict", "resource_exhaustion", "avoidance",
    }
    assert 3 <= len(schema["chip_groups"]) <= 5
    assert 1 <= len(schema["optional_questions"]) <= 2
    for group in schema["chip_groups"]:
        assert group["mode"] in {"single", "multi"}
        assert 2 <= len(group["options"]) <= 4
        for option in group["options"]:
            assert 1 <= len(option["label"]) <= 40
    # профиль действительно прочитан в момент старта
    assert started["profile_summary"]["user_id"] == "u_test_001"


def test_start_persists_step_by_step_session_file(client, tmp_path):
    started = _start(client, FAMILY_QUERY)

    path = client.sessions_dir / f"{started['session_id']}.json"
    assert path.exists()

    raw = json.loads(path.read_text(encoding="utf-8"))
    session = SessionFile.model_validate(raw)
    assert session.raw_query == FAMILY_QUERY
    assert session.stage == "awaiting_calibration"
    assert session.initial_extraction is not None
    assert session.calibration_schema is not None
    assert session.llm is not None and session.llm.mode == "mock"
    steps = [event.step for event in session.events]
    assert "session_created" in steps and "agent1_analysis" in steps
    assert session.final_context_payload is None


def test_full_calibration_produces_final_payload(client):
    started = _start(client)
    result = _answer_all(client, started)

    assert result["stage"] == "context_collected"
    payload = result["final_context_payload"]
    assert payload is not None

    groups = {g["id"]: g for g in started["calibration_schema"]["chip_groups"]}
    calibration_constraints = [c for c in payload["confirmed_constraints"] if c["source"] == "calibration"]
    answered = [c for c in calibration_constraints if c["answered"]]
    assert len(answered) == len(groups)
    assert all(c["answers"] for c in answered)

    assert payload["profile_facts_in_play"], "факты профиля обязаны попасть в payload"
    assert payload["linguistic_flags"], "лингвистические маркеры обязаны попасть в payload"
    assert payload["completeness"]["score"] > 0
    assert payload["open_answers"][0]["answer"].startswith("Да, решил уйти")
    assert payload["handoff_notes"]

    # файл на диске совпадает с ответом API и содержит ответы и payload
    saved = SessionFile.model_validate_json(
        (client.sessions_dir / f"{started['session_id']}.json").read_text(encoding="utf-8")
    )
    assert saved.calibration_answers is not None
    assert saved.calibration_answers.skipped is False
    assert saved.final_context_payload is not None
    assert saved.stage == "context_collected"
    assert [e.step for e in saved.events][-1] == "context_assembled"


def test_skip_calibration_is_a_valid_path(client):
    started = _start(client)
    response = client.post(
        f"/api/session/{started['session_id']}/calibrate",
        json={"selected_chips": {}, "optional_answers": {}, "skipped": True},
    )
    assert response.status_code == 200, response.text
    session = response.json()
    payload = session["final_context_payload"]

    assert session["calibration_answers"]["skipped"] is True
    assert payload["completeness"]["skipped"] is True
    assert payload["completeness"]["level"] == "low"
    assert payload["remaining_unknowns"], "при пропуске белые пятна обязаны остаться в payload"
    assert any("Калибровка пропущена" in note for note in payload["handoff_notes"])
    assert all(not a["answer"] for a in payload["open_answers"])
    assert any("зонд не сработал" in a["read"] for a in payload["open_answers"])

    # чипсы, переданные вместе со skipped, игнорируются, а не подмешиваются
    groups = started["calibration_schema"]["chip_groups"]
    response = client.post(
        f"/api/session/{started['session_id']}/calibrate",
        json={
            "selected_chips": {groups[0]["id"]: [groups[0]["options"][0]["id"]]},
            "optional_answers": {},
            "skipped": True,
        },
    )
    assert response.status_code == 200
    payload = response.json()["final_context_payload"]
    assert not [c for c in payload["confirmed_constraints"] if c["source"] == "calibration" and c["answered"]]


def test_profile_guard_does_not_ask_about_known_facts(client):
    started = _start(client)
    parameters = " ".join(g["parameter"].lower() for g in started["calibration_schema"]["chip_groups"])

    # финансы, ипотека, режим занятости и энергия есть в актуальном профиле
    assert "подушк" not in parameters
    assert "ипотек" not in parameters
    # а истёкший оффер (L6) спрашивать можно и нужно
    assert "план" in parameters or "отход" in parameters
    known = {k["source_id"] for k in started["initial_extraction"]["known_from_profile"]}
    assert {"L1", "L2", "L6"} <= known


def test_mock_is_deterministic_per_query(client):
    first = _start(client, CAREER_QUERY)
    second = _start(client, CAREER_QUERY)
    assert [g["id"] for g in first["calibration_schema"]["chip_groups"]] == [
        g["id"] for g in second["calibration_schema"]["chip_groups"]
    ]
    assert first["initial_extraction"]["stuck_type"] == second["initial_extraction"]["stuck_type"]
    assert first["session_id"] != second["session_id"]


def test_unknown_option_is_rejected(client):
    started = _start(client)
    group = started["calibration_schema"]["chip_groups"][0]
    response = client.post(
        f"/api/session/{started['session_id']}/calibrate",
        json={"selected_chips": {group["id"]: ["not_a_real_option"]}, "optional_answers": {}, "skipped": False},
    )
    assert response.status_code == 422
    assert "неизвестные варианты" in response.text


def test_multi_choice_violation_is_rejected(client):
    started = _start(client)
    single = next(g for g in started["calibration_schema"]["chip_groups"] if g["mode"] == "single")
    response = client.post(
        f"/api/session/{started['session_id']}/calibrate",
        json={
            "selected_chips": {single["id"]: [single["options"][0]["id"], single["options"][1]["id"]]},
            "optional_answers": {},
            "skipped": False,
        },
    )
    assert response.status_code == 422
    assert "single-choice" in response.text


def test_unknown_and_malformed_sessions(client):
    assert client.post("/api/session/sess_doesnotexist/calibrate", json={"skipped": True}).status_code == 404
    assert client.get("/api/session/..%2F..%2Fetc%2Fpasswd").status_code == 404
    assert client.get("/api/session/sess_doesnotexist").status_code == 404


def test_query_validation(client):
    assert client.post("/api/session/start", json={"query": "  а  "}).status_code == 422
    assert client.post("/api/session/start", json={"query": "   "}).status_code == 422
    assert client.post("/api/session/start", json={}).status_code == 422
    assert client.post("/api/session/start", json={"query": "x" * 5000}).status_code == 422


def test_session_can_be_read_back(client):
    started = _start(client)
    _answer_all(client, started)
    response = client.get(f"/api/session/{started['session_id']}")
    assert response.status_code == 200
    assert response.json()["final_context_payload"] is not None


def test_real_mode_without_key_returns_400(client, monkeypatch):
    monkeypatch.setenv("USE_MOCK_LLM", "false")
    monkeypatch.delenv("HYDRA_API_KEY", raising=False)
    response = client.post("/api/session/start", json={"query": CAREER_QUERY})
    assert response.status_code == 400
    detail = response.json()["detail"]
    assert "API-ключ" in detail["message"]
    assert any("HYDRA_API_KEY" in line for line in detail["diagnostics"])


def test_mock_mode_never_persists_api_key(client):
    response = client.post(
        "/api/session/start",
        json={
            "query": CAREER_QUERY,
            "llm": {"provider": "hydra", "model": "grok-4.7", "api_key": "mock-key-must-not-leak"},
        },
    )
    assert response.status_code == 200
    session_id = response.json()["session_id"]
    raw = (client.sessions_dir / f"{session_id}.json").read_text(encoding="utf-8")
    assert "mock-key-must-not-leak" not in raw
    assert response.json()["llm"]["mode"] == "mock"


def test_broken_llm_output_returns_502(client, monkeypatch):
    def broken(*args, **kwargs):  # noqa: ANN002, ANN003
        return '{"initial_extraction": {"domain": "x"}}'

    monkeypatch.setattr(llm_client.mock_llm, "generate", broken)
    response = client.post("/api/session/start", json={"query": CAREER_QUERY})
    assert response.status_code == 502


def test_prompt_file_is_present_and_substantive():
    text = config.AGENT1_PROMPT_FILE.read_text(encoding="utf-8")
    assert len(text) > 4000
    for anchor in ("Шаг 1", "Шаг 5", "chip_groups", "optional_questions", "known_from_profile"):
        assert anchor in text
