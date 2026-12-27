"""Итерация 3: Агент 4 (Tough_Strategist) — досье, углубление и кросс-экзамен."""

from __future__ import annotations

import pytest

from backend.app import config
from backend.app.schemas import DOSSIER_BLOCK_IDS, Agent4CrossExamOutput, SessionFile
from backend.app.services import prompts
from backend.tests.conftest import CAREER_QUERY

MANDATORY_IDS = ["verdict", "reality_vs_strategy", "leverage_action"]


def _assert_adaptive_blocks(ids: list[str]) -> None:
    """Набор блоков адаптивный: 3–5 блоков, обязательные на месте, психология — только по сигналу."""
    assert 3 <= len(ids) <= 5, ids
    assert len(set(ids)) == len(ids), ids
    assert ids[-1] == "leverage_action", ids
    assert [block_id for block_id in ids if block_id in MANDATORY_IDS] == MANDATORY_IDS
    assert all(block_id in DOSSIER_BLOCK_IDS for block_id in ids), ids
    assert "root_reframing" not in ids, ids
    assert sum(block_id in ids for block_id in ("hidden_context", "failure_modes")) == 1, ids


def _prepare(client, query: str = CAREER_QUERY) -> dict:
    """Шаг 1: старт + калибровка (skip)."""
    started = client.post("/api/session/start", json={"query": query})
    assert started.status_code == 200, started.text
    session_id = started.json()["session_id"]
    calibrated = client.post(
        f"/api/session/{session_id}/calibrate",
        json={"selected_chips": {}, "optional_answers": {}, "skipped": True},
    )
    assert calibrated.status_code == 200, calibrated.text
    return calibrated.json()


def _diagnose(client, query: str = CAREER_QUERY) -> tuple[str, dict]:
    """Шаг 2 целиком: рой N=8 → зонды до итога. Возвращает id сессии и снапшот состояния."""
    session = _prepare(client, query)
    session_id = session["session_id"]
    initial = client.post(f"/api/session/{session_id}/swarm/init", json={"hypotheses_count": 6})
    assert initial.status_code == 200, initial.text
    payload = initial.json()
    snapshot = {
        **session,
        "hypotheses_count": payload["hypotheses_count"],
        "hypotheses_swarm": payload["hypotheses_swarm"],
        "stage": payload["stage"],
        "current_probe": payload["probe"],
        "probes_history": [],
    }
    probe = payload["probe"]
    for _ in range(6):
        answered = client.post(
            f"/api/session/{session_id}/probe",
            json={"option_ids": [probe["options"][0]["id"]], "free_text": "", "nothing_fits": False},
        )
        assert answered.status_code == 200, answered.text
        data = answered.json()
        snapshot = {
            **snapshot,
            "hypotheses_swarm": data["hypotheses_swarm"],
            "probes_history": snapshot["probes_history"] + [data["applied"]],
            "current_probe": data["next_probe"],
            "diagnosis_summary": data["diagnosis_summary"],
            "stage": data["stage"],
        }
        if data["diagnosis_summary"]:
            return session_id, snapshot
        probe = data["next_probe"]
        assert probe is not None, "воронка не остановилась и не выдала следующий зонд"
    raise AssertionError("воронка не остановилась за 6 зондов")


def _generate(client, session_id: str, snapshot: dict | None = None) -> dict:
    payload = {"session_snapshot": snapshot} if snapshot else {}
    response = client.post(f"/api/session/{session_id}/dossier/generate", json=payload)
    assert response.status_code == 200, response.text
    return response.json()


def _react(client, session_id: str, block_id: str, action: str, note: str | None = None) -> dict:
    body: dict = {"action": action}
    if note is not None:
        body["user_note"] = note
    return client.post(f"/api/session/{session_id}/dossier/block/{block_id}/react", json=body).json()


def _block(payload: dict, block_id: str) -> dict:
    return next(block for block in payload["dossier"]["blocks"] if block["id"] == block_id)


def test_dossier_generates_five_blocks_and_persists(client):
    session_id, _ = _diagnose(client)
    # после остановки воронки в сессии уже есть заготовка досье
    pending = client.get(f"/api/session/{session_id}").json()
    assert pending["dossier"]["status"] == "pending"
    assert pending["dossier"]["blocks"] == []

    payload = _generate(client, session_id)

    dossier = payload["dossier"]
    assert dossier["status"] == "ready"
    assert payload["stage"] == "dossier_ready"
    assert payload["cached"] is False
    _assert_adaptive_blocks([block["id"] for block in dossier["blocks"]])
    assert dossier["strategist_note"]

    for block in dossier["blocks"]:
        assert block["title"]
        assert len(block["content"]) >= 120
        assert block["evidence_refs"], block["id"]
        assert block["feedback"] is None
        assert block["interactions"] == []

    assert payload["llm"] and payload["llm"][0]["mode"] == "mock"

    stored = SessionFile.model_validate_json((client.sessions_dir / f"{session_id}.json").read_text(encoding="utf-8"))
    assert stored.dossier is not None and stored.dossier.status == "ready"
    assert 3 <= len(stored.dossier.blocks) <= 5
    assert stored.stage == "dossier_ready"


def test_dossier_generate_is_idempotent(client):
    session_id, _ = _diagnose(client)
    first = _generate(client, session_id)
    second = _generate(client, session_id)

    assert second["cached"] is True
    assert second["llm"] == []
    assert first["dossier"]["blocks"] == second["dossier"]["blocks"]


def test_dossier_requires_diagnosis(client):
    session = _prepare(client)
    response = client.post(f"/api/session/{session['session_id']}/dossier/generate", json={})
    assert response.status_code == 409
    assert "воронк" in response.json()["detail"].lower()


def test_dossier_unknown_session_is_404(client):
    response = client.post("/api/session/sess_20260101T000000_abcdef/dossier/generate", json={})
    assert response.status_code == 404


def test_hit_marks_feedback_without_llm_call(client):
    session_id, _ = _diagnose(client)
    _generate(client, session_id)
    payload = _react(client, session_id, "verdict", "hit")

    assert payload["llm"] == []
    assert payload["interaction"] is None
    assert payload["block"]["feedback"] == "hit"
    assert _block(payload, "verdict")["feedback"] == "hit"

    stored = SessionFile.model_validate_json((client.sessions_dir / f"{session_id}.json").read_text(encoding="utf-8"))
    assert stored.dossier is not None
    assert stored.dossier.block("verdict").feedback == "hit"


def test_deep_dive_appends_interaction_and_keeps_content(client):
    session_id, _ = _diagnose(client)
    before = _generate(client, session_id)
    # набор блоков адаптивный: углубляем первый содержательный блок этой сессии
    block_id = next(block["id"] for block in before["dossier"]["blocks"] if block["id"] != "verdict")
    original = _block(before, block_id)["content"]

    payload = _react(client, session_id, block_id, "deep_dive")

    interaction = payload["interaction"]
    assert interaction["type"] == "deep_dive"
    assert interaction["mode"] is None
    assert len(interaction["strategist_reply"]) >= 120
    assert interaction["updated_content"] is None
    assert _block(payload, block_id)["content"] == original
    assert payload["block"]["feedback"] is None
    assert payload["llm"] and payload["llm"][0]["mode"] == "mock"

    stored = SessionFile.model_validate_json((client.sessions_dir / f"{session_id}.json").read_text(encoding="utf-8"))
    assert stored.dossier is not None
    assert len(stored.dossier.block(block_id).interactions) == 1


def test_challenge_without_new_fact_holds_position(client):
    session_id, _ = _diagnose(client)
    before = _generate(client, session_id)
    original = _block(before, "verdict")["content"]

    payload = _react(
        client,
        session_id,
        "verdict",
        "challenge",
        "Мне кажется, дело не в этом: просто сейчас не мой этап, и насиловать себя не хочу.",
    )

    interaction = payload["interaction"]
    assert interaction["mode"] == "resistance"
    assert interaction["updated_content"] is None
    assert interaction["user_note"]
    assert payload["block"]["feedback"] == "challenged"
    assert _block(payload, "verdict")["content"] == original


def test_challenge_with_new_fact_rewrites_block(client):
    session_id, _ = _diagnose(client)
    before = _generate(client, session_id)
    original = _block(before, "reality_vs_strategy")["content"]

    payload = _react(
        client,
        session_id,
        "reality_vs_strategy",
        "challenge",
        "На самом деле оффер уже отозвали 12 декабря, и денег осталось на 2 месяца, а не на полгода.",
    )

    interaction = payload["interaction"]
    assert interaction["mode"] == "model_miss"
    assert interaction["updated_content"] and len(interaction["updated_content"]) >= 120
    assert interaction["updated_content"] != original
    assert _block(payload, "reality_vs_strategy")["content"] == interaction["updated_content"]
    assert payload["block"]["feedback"] == "challenged"


def test_challenge_requires_note(client):
    session_id, _ = _diagnose(client)
    _generate(client, session_id)
    response = client.post(
        f"/api/session/{session_id}/dossier/block/verdict/react",
        json={"action": "challenge", "user_note": "   "},
    )
    assert response.status_code == 422
    assert "текст" in response.json()["detail"]["message"].lower()


def test_react_before_generate_returns_409(client):
    session_id, _ = _diagnose(client)
    response = client.post(f"/api/session/{session_id}/dossier/block/verdict/react", json={"action": "hit"})
    assert response.status_code == 409
    assert "досье" in response.json()["detail"].lower()


def test_unknown_block_is_404(client):
    session_id, _ = _diagnose(client)
    _generate(client, session_id)
    response = client.post(
        f"/api/session/{session_id}/dossier/block/no_such_block/react",
        json={"action": "hit"},
    )
    assert response.status_code == 404


def test_dossier_generate_from_client_snapshot(client):
    """Serverless-фолбэк: файла сессии нет, но клиент прислал полное состояние."""
    session_id, _ = _diagnose(client)
    stored = client.get(f"/api/session/{session_id}").json()
    (client.sessions_dir / f"{session_id}.json").unlink()

    payload = _generate(client, session_id, snapshot=stored)
    _assert_adaptive_blocks([block["id"] for block in payload["dossier"]["blocks"]])
    assert (client.sessions_dir / f"{session_id}.json").exists()

    restored = client.get(f"/api/session/{session_id}").json()
    assert restored["stage"] == "dossier_ready"
    assert restored["dossier"]["status"] == "ready"


def test_agent4_prompts_cover_three_modes():
    dossier = prompts.agent4_system_prompt("dossier")
    deep_dive = prompts.agent4_system_prompt("deep_dive")
    challenge = prompts.agent4_system_prompt("challenge")

    for block_id in DOSSIER_BLOCK_IDS:
        assert block_id in dossier
    assert "JSON SCHEMA" in dossier
    # анти-подхалимское правило и оба вердикта обязаны быть в промпте кросс-экзамена
    assert "resistance" in challenge and "model_miss" in challenge
    assert "updated_content" in challenge
    for marker in ("Стоп-лист", "Фаза 0", "Порог перехода", "Фаза 1", "Первый открывающий шаг"):
        assert marker in dossier
    assert "проверочный вопрос" in deep_dive.lower()
    assert config.AGENT4_PROMPT_FILE.exists() and config.AGENT4_CHALLENGE_FILE.exists()


@pytest.mark.parametrize("block_id", ["", "verdict ", "VERDICT"])
def test_block_id_is_validated(client, block_id):
    session_id, _ = _diagnose(client)
    _generate(client, session_id)
    response = client.post(
        f"/api/session/{session_id}/dossier/block/{block_id}/react",
        json={"action": "hit"},
    )
    assert response.status_code in {404, 405}


def test_model_miss_without_new_redaction_is_accepted_fail_open():
    """Fail-open: model_miss без новой редакции — предупреждение, а не отказ от ответа LLM."""
    base = {
        "verdict": "model_miss",
        "strategist_reply": "Факт принят: срок сдвинулся." * 6,
        "updated_content": None,
    }
    accepted = Agent4CrossExamOutput(**base)
    assert accepted.verdict == "model_miss"
    assert accepted.updated_content is None

    ok = Agent4CrossExamOutput(**{**base, "updated_content": "Новая редакция блока с фактом срока. " * 4})
    assert ok.verdict == "model_miss"


def test_agent4_budget_is_wider_than_default():
    """Пять блоков досье не влезают в общий лимит токенов — у Агента 4 свой, более широкий."""
    assert config.agent4_max_tokens() >= 8000
    # вызов и ремонт-ретрай делят общий бюджет 170 с, а не складываются в 340
    assert config.agent4_timeout_seconds() == config.llm_timeout_seconds() == 170
