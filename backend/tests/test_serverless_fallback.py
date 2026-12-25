"""Калибровка без файла сессии: serverless-фолбэк по снимку от клиента (Vercel)."""

from __future__ import annotations

from backend.tests.conftest import CAREER_QUERY


def _snapshot(started: dict) -> dict:
    return {
        "raw_query": started["raw_query"],
        "initial_extraction": started["initial_extraction"],
        "calibration_schema": started["calibration_schema"],
        "llm": started["llm"],
    }


def test_calibrate_restores_session_from_snapshot(client):
    started = client.post("/api/session/start", json={"query": CAREER_QUERY}).json()
    session_id = started["session_id"]

    # имитируем холодный инстанс: файла сессии на диске нет
    (client.sessions_dir / f"{session_id}.json").unlink()

    response = client.post(
        f"/api/session/{session_id}/calibrate",
        json={
            "selected_chips": {},
            "optional_answers": {},
            "skipped": True,
            "session_snapshot": _snapshot(started),
        },
    )
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["session_id"] == session_id
    assert payload["stage"] == "context_collected"
    assert payload["calibration_answers"]["skipped"] is True
    assert [e["step"] for e in payload["events"]].count("session_restored") == 1
    # восстановленная сессия снова пишется на диск, чтобы инспектор её увидел
    assert (client.sessions_dir / f"{session_id}.json").exists()


def test_calibrate_without_file_and_without_snapshot_is_404(client):
    response = client.post(
        "/api/session/sess_20260101T000000_abcdef/calibrate",
        json={"selected_chips": {}, "optional_answers": {}, "skipped": True},
    )
    assert response.status_code == 404
    assert "не найдена" in response.json()["detail"]


def test_snapshot_does_not_override_existing_session(client):
    started = client.post("/api/session/start", json={"query": CAREER_QUERY}).json()
    session_id = started["session_id"]
    tampered = _snapshot(started)
    tampered["raw_query"] = "Другой запрос, которого не было в сессии."

    response = client.post(
        f"/api/session/{session_id}/calibrate",
        json={"selected_chips": {}, "optional_answers": {}, "skipped": True, "session_snapshot": tampered},
    )
    assert response.status_code == 200, response.text
    assert response.json()["raw_query"] == CAREER_QUERY
    assert all(e["step"] != "session_restored" for e in response.json()["events"])
