"""Воронка парадоксов: 3×5 → 2×4 → 1×3, источники сигналов и передача истин дальше."""

from __future__ import annotations

import json

from backend.app import store
from backend.app.schemas import (
    PARADOX_ROUND_SIZES,
    FinalContextPayload,
    SessionFile,
)
from backend.app.services import paradox_flow, prompts
from backend.tests.conftest import CAREER_QUERY

FAMILY_ZERO_QUERY = (
    "Я не работаю, доход = 0. На мне двое детей и аренда 60 000. "
    "Хочу развестись, но не понимаю, с чего начать."
)
FREE_TEXT = "Мне помогает брат, он переводит 40 000 в месяц."


def _calibrate(client, query: str = FAMILY_ZERO_QUERY) -> dict:
    started = client.post("/api/session/start", json={"query": query}).json()
    calibrated = client.post(
        f"/api/session/{started['session_id']}/calibrate",
        json={"selected_chips": {}, "optional_answers": {}, "skipped": True},
    )
    assert calibrated.status_code == 200, calibrated.text
    return calibrated.json()


def _init(client, session_id: str) -> dict:
    response = client.post(f"/api/session/{session_id}/paradox/init", json={})
    assert response.status_code == 200, response.text
    return response.json()


def _submit(client, session_id: str, round_payload: dict, *, free_text: str = "", skip: bool = False) -> dict:
    answers = []
    for index, paradox in enumerate(round_payload["paradoxes"]):
        answers.append(
            {
                "paradox_id": paradox["id"],
                "selected_options": [paradox["options"][0]],
                "free_text": free_text if index == 0 else "",
            }
        )
    response = client.post(
        f"/api/session/{session_id}/paradox/submit",
        json={"answers": answers, "skip_remaining": skip},
    )
    assert response.status_code == 200, response.text
    return response.json()


def _assert_round_shape(round_payload: dict, number: int) -> None:
    paradoxes, options = PARADOX_ROUND_SIZES[number]
    assert round_payload["round_number"] == number
    assert len(round_payload["paradoxes"]) == paradoxes
    for paradox in round_payload["paradoxes"]:
        assert len(paradox["options"]) == options
        assert len(set(paradox["options"])) == options
        assert paradox["title"] and paradox["question"]
        assert paradox["selected_options"] == []
        assert paradox["free_text"] is None


# ───────────────────────── 1. калибровка разгружена ─────────────────────────


def test_calibration_no_longer_asks_open_questions(client):
    calibrated = _calibrate(client)
    assert calibrated["calibration_schema"]["optional_questions"] == []
    assert 3 <= len(calibrated["calibration_schema"]["chip_groups"]) <= 5
    assert calibrated["final_context_payload"]["open_answers"] == []


def test_calibration_keeps_only_hard_fact_dimensions(client):
    calibrated = _calibrate(client)
    groups = {group["id"]: group["parameter"] for group in calibrated["calibration_schema"]["chip_groups"]}
    assert groups, "калибровка не может быть пустой"
    forbidden = {"decision_owner", "downside", "leverage", "resistance"}
    assert not (set(groups) & forbidden), f"абстрактные параметры ушли в парадоксы: {groups}"
    assert all(group["mode"] in {"single", "multi"} for group in calibrated["calibration_schema"]["chip_groups"])


# ───────────────────────── 2. раунды и строгие размеры ─────────────────────────


def test_init_returns_round_one_3x5(client):
    session = _calibrate(client)
    response = _init(client, session["session_id"])

    assert response["stage"] == "paradox_in_progress"
    assert response["funnel"]["status"] == "round_1"
    assert response["funnel"]["current_round"] == 1
    assert response["round"]["title"] == "Карта аномалий"
    _assert_round_shape(response["round"], 1)

    titles = [item["title"] for item in response["round"]["paradoxes"]]
    assert len(set(titles)) == 3, "три парадокса обязаны быть разноплановыми"


def test_paradox_init_survives_serverless_snapshot(client):
    session = _calibrate(client)
    _init(client, session["session_id"])
    snapshot = store.load_session(session["session_id"]).model_dump(mode="json")
    store.session_path(session["session_id"]).unlink()

    restored = client.post(
        f"/api/session/{session['session_id']}/paradox/init",
        json={"session_snapshot": snapshot},
    )
    assert restored.status_code == 200, restored.text
    assert restored.json()["funnel"]["status"] == "round_1"
    assert restored.json()["round"]["paradoxes"]


def test_paradox_init_is_idempotent(client):
    session = _calibrate(client)
    first = _init(client, session["session_id"])
    again = _init(client, session["session_id"])
    assert again["funnel"]["status"] == "round_1"
    assert again["round"] == first["round"]
    assert again["llm"] == [], "повторный init не должен тратить LLM-вызов"


def test_round_two_grabs_free_text_and_has_2x4(client):
    session = _calibrate(client)
    first = _init(client, session["session_id"])
    second = _submit(client, session["session_id"], first["round"], free_text=FREE_TEXT)

    assert second["funnel"]["status"] == "round_2"
    assert second["round"]["title"] == "Расщепление узлов"
    _assert_round_shape(second["round"], 2)

    first_round = second["funnel"]["rounds"][0]
    answered = first_round["paradoxes"][0]
    assert answered["free_text"] == FREE_TEXT
    assert answered["free_text_signal_source"] == "VERBATIM_USER_FACT"
    assert answered["selected_options"]
    assert answered["selected_signal_source"] == "APPROXIMATE_UI_CHIP"

    # свободный текст Раунда 1 немедленно становится новым следом Раунда 2
    assert "40 000" in second["round"]["paradoxes"][0]["question"]


def test_round_three_is_1x3_and_finishes_with_completed(client):
    session = _calibrate(client)
    first = _init(client, session["session_id"])
    second = _submit(client, session["session_id"], first["round"], free_text=FREE_TEXT)
    third = _submit(client, session["session_id"], second["round"])

    assert third["funnel"]["status"] == "round_3"
    _assert_round_shape(third["round"], 3)

    done = _submit(client, session["session_id"], third["round"])
    assert done["completed"] is True
    assert done["skipped"] is False
    assert done["funnel"]["status"] == "completed"
    assert done["round"] is None
    truths = done["funnel"]["synthesized_truths"]
    assert 3 <= len(truths) <= 5, f"нужно 3–5 корневых механизмов, а не {len(truths)}"
    assert done["stage"] == "paradox_ready"

    saved = SessionFile.model_validate_json(
        (client.sessions_dir / f"{session['session_id']}.json").read_text(encoding="utf-8")
    )
    assert saved.paradox_funnel is not None
    assert [item.round_number for item in saved.paradox_funnel.rounds] == [1, 2, 3]
    assert saved.final_context_payload is not None
    assert saved.final_context_payload.synthesized_truths
    assert "VERBATIM_USER_FACT" in " ".join(event.note for event in saved.events)
    assert any(event.step == "paradox_round_submitted" for event in saved.events)


def test_free_text_hard_fact_updates_verified_constraints(client):
    session = _calibrate(client)
    first = _init(client, session["session_id"])
    done = _submit(client, session["session_id"], first["round"], free_text=FREE_TEXT, skip=True)

    assert done["funnel"]["status"] == "skipped"
    saved = store.load_session(session["session_id"])
    assert saved.final_context_payload is not None
    new_fact = next(
        entry
        for entry in saved.final_context_payload.verified_constraints
        if FREE_TEXT in " ".join(entry.answers)
    )
    assert new_fact.signal_source == "VERBATIM_USER_FACT"
    assert new_fact.source == "calibration"
    sources = json.loads(prompts.signal_sources_payload(saved.final_context_payload))
    assert any(item["kind"] == "paradox_free_text" for item in sources["verbatim_user_facts"])


# ───────────────────────── 3. досрочный выход ─────────────────────────


def test_skip_remaining_closes_funnel_without_round_two(client):
    session = _calibrate(client)
    first = _init(client, session["session_id"])
    done = _submit(client, session["session_id"], first["round"], skip=True)

    assert done["completed"] is True
    assert done["skipped"] is True
    assert done["funnel"]["status"] == "skipped"
    assert len(done["funnel"]["rounds"]) == 1
    assert 3 <= len(done["funnel"]["synthesized_truths"]) <= 5
    assert done["stage"] == "paradox_ready"


# ───────────────────────── 4. ошибки и порядок этапов ─────────────────────────


def test_init_before_calibration_is_409(client):
    started = client.post("/api/session/start", json={"query": CAREER_QUERY}).json()
    response = client.post(f"/api/session/{started['session_id']}/paradox/init", json={})
    assert response.status_code == 409


def test_unknown_option_is_422_with_details(client):
    session = _calibrate(client)
    first = _init(client, session["session_id"])
    paradox = first["round"]["paradoxes"][0]
    response = client.post(
        f"/api/session/{session['session_id']}/paradox/submit",
        json={
            "answers": [
                {"paradox_id": paradox["id"], "selected_options": ["вариант из воздуха"], "free_text": ""}
            ]
        },
    )
    assert response.status_code == 422
    detail = response.json()["detail"]
    assert detail["errors"]


def test_swarm_is_blocked_until_funnel_finishes(client):
    session = _calibrate(client)
    _init(client, session["session_id"])
    blocked = client.post(
        f"/api/session/{session['session_id']}/swarm/init", json={"hypotheses_count": 6}
    )
    assert blocked.status_code == 409
    assert "paradox" in blocked.text.lower() or "парадокс" in blocked.text.lower()

    _submit(client, session["session_id"], _init(client, session["session_id"])["round"], skip=True)
    allowed = client.post(
        f"/api/session/{session['session_id']}/swarm/init", json={"hypotheses_count": 6}
    )
    assert allowed.status_code == 200, allowed.text


def test_legacy_swarm_after_calibration_still_works(client):
    """Старые клиенты/тесты, не знающие о воронке, не ломаются: они её просто пропускают."""
    session = _calibrate(client, CAREER_QUERY)
    response = client.post(f"/api/session/{session['session_id']}/swarm/init", json={"hypotheses_count": 6})
    assert response.status_code == 200, response.text


# ───────────────────────── 5. промпты и передача истин ─────────────────────────


def test_paradox_prompts_carry_history_and_anti_parrot_rules(client):
    session = _calibrate(client)
    context = FinalContextPayload.model_validate(session["final_context_payload"])
    profile = store.load_profile()
    prompt = prompts.paradox_round_user_prompt(context, profile, 2, [], None)
    assert "## РЕЖИМ: paradox_round" in prompt
    assert "## НОМЕР РАУНДА: 2" in prompt
    assert "АНТИ-ПОПУГАЙ" in prompt
    assert "ИСТОРИЯ ПАРАДОКСОВ" in prompt

    synthesis = prompts.paradox_synthesis_user_prompt(context, profile, [], True, None)
    assert "## РЕЖИМ: paradox_synthesis" in synthesis
    assert "ДОСРОЧНЫЙ ВЫХОД: true" in synthesis


def test_truths_flow_into_swarm_and_dossier_prompts(client):
    session = _calibrate(client)
    first = _init(client, session["session_id"])
    _submit(client, session["session_id"], first["round"], free_text=FREE_TEXT, skip=True)

    saved = store.load_session(session["session_id"])
    context = saved.final_context_payload
    assert context is not None and context.synthesized_truths
    truth = context.synthesized_truths[0]

    swarm_prompt = prompts.agent2_user_prompt(context, store.load_profile(), 8, 2)
    dossier_prompt = prompts.agent4_dossier_user_prompt(context, store.load_profile(), [], [], None)
    assert "ВСКРЫТЫЕ ИСТИНЫ ВОРОНКИ ПАРАДОКСОВ" in swarm_prompt
    assert truth in swarm_prompt
    assert "SYNTHESIZED_TRUTHS" in dossier_prompt
    assert truth in dossier_prompt


def test_paradox_flow_rejects_finished_funnel(client):
    session = _calibrate(client)
    first = _init(client, session["session_id"])
    _submit(client, session["session_id"], first["round"], skip=True)
    saved = store.load_session(session["session_id"])
    try:
        paradox_flow.submit_round(saved, store.load_profile(), [], False, None)
    except paradox_flow.ParadoxAlreadyFinished:
        pass
    else:  # pragma: no cover
        raise AssertionError("завершённая воронка не должна принимать ответы")
