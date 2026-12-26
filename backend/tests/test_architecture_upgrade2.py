"""Апгрейд 2/3: иерархия правды Радара, источники сигнала и адаптивные блоки досье."""

from __future__ import annotations

import json

import pytest
from pydantic import ValidationError

from backend.app import store
from backend.app.schemas import (
    DOSSIER_BLOCK_IDS,
    DOSSIER_MANDATORY_BLOCK_IDS,
    ConstraintEntry,
    FinalContextPayload,
    OpenAnswerRead,
    Probe,
    SwarmHypothesis,
)
from backend.app.services import dossier_generator, dossier_plan, prompts
from backend.tests.conftest import CAREER_QUERY

TECH_KEY_RE = ("калибровка.", "гипотеза.", "профиль.", "отсечено.", "зонд.")


# ─────────────────────────────── фабрики ───────────────────────────────


def _hypothesis(
    hyp_id: str,
    slice_name: str,
    weight: float,
    status: str = "active",
    title: str | None = None,
) -> SwarmHypothesis:
    return SwarmHypothesis(
        id=hyp_id,
        slice=slice_name,
        title=title or f"Механизм {hyp_id}",
        description=f"Описание механизма {hyp_id}",
        initial_priority=3,
        weight=weight,
        previous_weight=weight,
        status=status,
    )


def _context(**kwargs) -> FinalContextPayload:
    base = {
        "situation_framing": "Домен: карьера. Тупик: стратегический, ставки высокие.",
        "domain": "карьера",
        "stuck_type": "execution_stall",
        "urgency": "high",
        "confirmed_constraints": [],
        "not_provided": [],
        "open_answers": [],
        "profile_facts_in_play": [],
        "linguistic_flags": [],
        "remaining_unknowns": [],
        "completeness": {"score": 55, "level": "medium", "skipped": False, "summary": "часть данных пропущена"},
    }
    base.update(kwargs)
    return FinalContextPayload.model_validate(base)


def _open_answer(question: str, answer: str) -> OpenAnswerRead:
    return OpenAnswerRead(
        question_id="q1",
        question=question,
        answer=answer,
        probes="спросили один раз",
        read="прямой ответ",
    )


def _probe() -> Probe:
    return Probe(
        step=1,
        probe_type="direct_fork",
        question="Что произошло после первого шага?",
        options=[
            {"id": "opt_1", "label": "Сделал и получил ответ"},
            {"id": "opt_2", "label": "Отложил до лучшего момента"},
            {"id": "opt_3", "label": "Не дошёл до действия"},
        ],
    )


def _constraint(parameter_id: str, parameter: str, answers: list[str], source: str = "calibration") -> ConstraintEntry:
    return ConstraintEntry(
        parameter_id=parameter_id,
        parameter=parameter,
        answers=answers,
        source=source,
        answered=True,
    )


# ─────────────────────── 1. план блоков и пороги срезов ───────────────────────


def test_mandatory_blocks_are_always_present_and_ordered():
    plan = dossier_plan.block_plan([])
    assert plan[:2] == ["verdict", "reality_vs_strategy"]
    assert plan[-1] == "leverage_action"
    assert set(DOSSIER_MANDATORY_BLOCK_IDS) <= set(plan)
    assert len(plan) == 4  # без сигнала срезов: обязательные + failure_modes


def test_psychological_block_appears_only_with_slice_signal():
    weak = [_hypothesis("H01", "attribution_and_illusions", 0.54)]
    strong = [_hypothesis("H01", "attribution_and_illusions", 0.55)]
    assert "self_deception" not in dossier_plan.block_plan(weak)
    assert "self_deception" in dossier_plan.block_plan(strong)


def test_action_goal_contradiction_opens_self_deception_block():
    profile = store.load_profile()
    evidence_backed = profile.model_copy(deep=True)
    assert evidence_backed.contradictions_and_defenses, "в демо-профиле должно быть противоречие"
    evidence_backed.contradictions_and_defenses[0].status = "active"
    evidence_backed.contradictions_and_defenses[0].evidence_count = 2
    assert dossier_plan.has_action_goal_contradiction(evidence_backed) is True
    assert "self_deception" in dossier_plan.block_plan([], evidence_backed)

    chip_only = evidence_backed.model_copy(deep=True)
    chip_only.contradictions_and_defenses[0].evidence_count = 1
    assert dossier_plan.has_action_goal_contradiction(chip_only) is False


def test_unconfirmed_hidden_context_is_replaced_by_failure_modes():
    plan = dossier_plan.block_plan([_hypothesis("H02", "hidden_context_and_payoff", 0.54)])
    assert "hidden_context" not in plan
    assert "failure_modes" in plan

    # 0.64 — ниже нового порога 0.65 даже при статусе confirmed
    below = dossier_plan.block_plan([_hypothesis("H02", "hidden_context_and_payoff", 0.64, "confirmed")])
    assert "hidden_context" not in below
    assert "failure_modes" in below

    confirmed = dossier_plan.block_plan([_hypothesis("H02", "hidden_context_and_payoff", 0.72, "confirmed")])
    assert "hidden_context" in confirmed
    assert "failure_modes" not in confirmed


def test_plan_never_exceeds_five_blocks_and_uses_known_ids():
    swarm = [
        _hypothesis("H01", "attribution_and_illusions", 0.71, "confirmed"),
        _hypothesis("H02", "hidden_context_and_payoff", 0.66, "confirmed"),
    ]
    plan = dossier_plan.block_plan(swarm, store.load_profile())
    assert len(plan) == 5
    assert all(block_id in DOSSIER_BLOCK_IDS for block_id in plan)


# ─────────────────────── 2. иерархия правды: confirmed vs excluded ───────────────────────


def test_confirmed_factors_prefer_confirmed_and_ignore_eliminated():
    swarm = [
        _hypothesis("H01", "root_anomaly_and_reframing", 0.81, "confirmed"),
        _hypothesis("H02", "root_anomaly_and_reframing", 0.70, "active"),
        _hypothesis("H09", "attribution_and_illusions", 0.05, "eliminated"),
    ]
    facts = dossier_plan.confirmed_factors(swarm)
    assert [item.id for item in facts] == ["H01"]


def test_confirmed_factors_fall_back_to_strong_living_versions():
    swarm = [
        _hypothesis("H01", "root_anomaly_and_reframing", 0.62, "active"),
        _hypothesis("H02", "root_anomaly_and_reframing", 0.40, "active"),
        _hypothesis("H03", "root_anomaly_and_reframing", 0.90, "eliminated"),
    ]
    facts = dossier_plan.confirmed_factors(swarm)
    assert [item.id for item in facts] == ["H01"]


def test_swarm_payload_separates_confirmed_from_excluded():
    swarm = [
        _hypothesis("H01", "root_anomaly_and_reframing", 0.74, "confirmed"),
        _hypothesis("H09", "attribution_and_illusions", 0.04, "eliminated"),
    ]
    payload = json.loads(prompts._dossier_swarm_payload(swarm, "заметка"))
    assert [item["id"] for item in payload["CONFIRMED_FACTORS"]] == ["H01"]
    assert payload["SLICE_STRENGTH"]["attribution_and_illusions"]["max_confidence"] == 0.0
    assert payload["CONFIRMED_FACTORS"][0]["status"] == "confirmed"


# ─────────────────────── 3. человеческие evidence_refs ───────────────────────


def test_technical_keys_are_translated_or_dropped():
    context = _context(
        confirmed_constraints=[_constraint("deadline", "Срок решения", ["до 1 марта"])],
        open_answers=[_open_answer("Что мешает?", "Жду ясности")],
    )
    swarm = [_hypothesis("H03", "root_anomaly_and_reframing", 0.72, "confirmed", "Нет даты решения")]
    refs = dossier_plan.humanize_evidence_refs(
        ["калибровка.deadline", "гипотеза.H03", "отсечено.H06", "профиль.blind_spots.B1", "свободный текст"],
        context,
        store.load_profile(),
        swarm,
    )
    assert "Срок решения: до 1 марта" in refs
    assert "Фактор: Нет даты решения" in refs
    assert "свободный текст" in refs
    for ref in refs:
        assert not any(ref.startswith(prefix) for prefix in TECH_KEY_RE), ref
        assert not dossier_plan.LATIN_KEY_RE.search(ref), ref


def test_fallback_refs_never_empty_and_never_technical():
    context = _context()
    swarm = [_hypothesis("H05", "root_anomaly_and_reframing", 0.66, "confirmed", "Обязательства съедают запас")]
    refs = dossier_plan.fallback_evidence_refs(swarm, [])
    assert refs
    assert refs[0].startswith("Фактор: ")
    assert dossier_plan.humanize_evidence_refs(["калибровка.unknown_key"], context, None, []) == []


# ─────────────────────── 4. схема досье: только блоки плана ───────────────────────


def _block(block_id: str) -> dict:
    return {
        "id": block_id,
        "title": "Заголовок",
        "content": "Достаточно длинный текст блока, который проходит проверку длины в сто двадцать знаков. " * 2,
        "evidence_refs": ["Фактор: нет даты решения"],
    }


def test_dossier_schema_requires_exact_plan():
    plan = ["verdict", "reality_vs_strategy", "failure_modes", "leverage_action"]
    model = dossier_generator._model_for(plan)
    payload = {"strategist_note": "заметка", "blocks": [_block(block_id) for block_id in plan]}
    assert [block.id for block in model.model_validate(payload).blocks] == plan

    extra = dict(payload, blocks=[*payload["blocks"], _block("hidden_context")])
    with pytest.raises(ValidationError):
        model.model_validate(extra)

    missing = dict(payload, blocks=payload["blocks"][:-1])
    with pytest.raises(ValidationError):
        model.model_validate(missing)


def test_dossier_schema_accepts_three_blocks_without_psychology():
    plan = ["verdict", "reality_vs_strategy", "leverage_action"]
    model = dossier_generator._model_for(plan)
    payload = {"strategist_note": "заметка", "blocks": [_block(block_id) for block_id in plan]}
    model.model_validate(payload)


# ─────────────────────── 5. источники сигнала в контексте и промптах ───────────────────────


def test_context_marks_signal_sources():
    assert ConstraintEntry(
        parameter_id="deadline", parameter="Срок", answers=["март"], source="calibration", answered=True
    ).signal_source == "APPROXIMATE_UI_CHIP"
    assert _open_answer("Что мешает?", "Жду").signal_source == "VERBATIM_USER_FACT"


def test_signal_sources_payload_splits_chips_and_verbatim():
    context = _context(
        confirmed_constraints=[
            _constraint("demand_signal", "Сигнал спроса", ["никакого сигнала"]),
            _constraint("profile_L1", "Переезд", ["аренда"], source="profile"),
        ],
        open_answers=[_open_answer("Что мешает?", "30 показов, 3 юзера, 0 оплат")],
    )
    payload = json.loads(prompts.signal_sources_payload(context))
    assert payload["approximate_ui_chips"][0]["source"] == "APPROXIMATE_UI_CHIP"
    assert payload["verbatim_user_facts"][0]["text"] == "30 показов, 3 юзера, 0 оплат"
    assert payload["profile_records"][0]["source"] == "PROFILE_RECORD"


def test_refinement_rule_reaches_agents():
    context = _context()
    profile = store.load_profile()
    swarm = [_hypothesis("H01", "root_anomaly_and_reframing", 0.71, "confirmed")]
    for prompt in (
        prompts.agent2_user_prompt(context, profile, 8, 2),
        prompts.agent3_probe_user_prompt(context, swarm, [], 1, 1, 3),
        prompts.agent3_verdicts_user_prompt(context, _probe(), {"option_ids": ["opt_2"], "free_text": ""}, swarm),
        prompts.agent4_dossier_user_prompt(context, profile, swarm, [], None),
        prompts.agent5_user_prompt(context, profile, swarm, [], None, None),
    ):
        assert "APPROXIMATE_UI_CHIP" in prompt
        assert "VERBATIM_USER_FACT" in prompt
        assert "refinement" in prompt


def test_dossier_prompt_lists_exact_plan_and_forbids_extra_blocks():
    profile = store.load_profile()
    swarm = [_hypothesis("H01", "root_anomaly_and_reframing", 0.71, "confirmed")]
    prompt = prompts.agent4_dossier_user_prompt(_context(), profile, swarm, [], None)
    assert "БЛОКИ ЭТОЙ СЕССИИ" in prompt
    assert "failure_modes" in prompt
    assert "EXCLUDED_HYPOTHESES" in prompt
    assert "калибровка.demand_signal" in prompt  # пример запрещённых ключей
    assert "CONFIRMED_FACTORS" in prompt


def test_static_prompt_speaks_about_adaptive_blocks_and_labels():
    dossier_prompt = prompts.agent4_system_prompt("dossier")
    assert "БЛОКИ ЭТОЙ СЕССИИ" in dossier_prompt
    assert "failure_modes" in dossier_prompt
    assert "гипотеза.H03" in dossier_prompt  # пример запрещённого ключа
    assert "refinement" in dossier_prompt


# ─────────────────────── 6. live-флоу: досье следует плану ───────────────────────


def _prepare(client, query: str = CAREER_QUERY) -> str:
    started = client.post("/api/session/start", json={"query": query})
    assert started.status_code == 200, started.text
    session_id = started.json()["session_id"]
    calibrated = client.post(
        f"/api/session/{session_id}/calibrate",
        json={"selected_chips": {}, "optional_answers": {}, "skipped": True},
    )
    assert calibrated.status_code == 200, calibrated.text
    return session_id


def _diagnose(client) -> str:
    session_id = _prepare(client)
    initial = client.post(f"/api/session/{session_id}/swarm/init", json={"hypotheses_count": 8})
    assert initial.status_code == 200, initial.text
    probe = initial.json()["probe"]
    for _ in range(6):
        answered = client.post(
            f"/api/session/{session_id}/probe",
            json={"option_ids": [probe["options"][0]["id"]], "free_text": "", "nothing_fits": False},
        )
        assert answered.status_code == 200, answered.text
        data = answered.json()
        if data["diagnosis_summary"]:
            return session_id
        probe = data["next_probe"]
        assert probe is not None
    raise AssertionError("воронка не остановилась за 6 зондов")


def test_live_dossier_blocks_follow_radar_plan(client):
    session_id = _diagnose(client)
    response = client.post(f"/api/session/{session_id}/dossier/generate", json={})
    assert response.status_code == 200, response.text
    dossier = response.json()["dossier"]

    ids = [block["id"] for block in dossier["blocks"]]
    assert 3 <= len(ids) <= 5
    assert set(DOSSIER_MANDATORY_BLOCK_IDS) <= set(ids)
    assert ids[-1] == "leverage_action"
    assert "root_reframing" not in ids
    assert sum(block_id in ids for block_id in ("hidden_context", "failure_modes")) == 1
    for block in dossier["blocks"]:
        assert block["evidence_refs"], block["id"]
        for ref in block["evidence_refs"]:
            assert not dossier_plan.TECHNICAL_REF_RE.match(ref), ref


def test_absent_psychological_block_is_404_with_reason(client):
    session_id = _diagnose(client)
    generated = client.post(f"/api/session/{session_id}/dossier/generate", json={}).json()["dossier"]
    ids = {block["id"] for block in generated["blocks"]}
    absent = next(block_id for block_id in ("hidden_context", "self_deception") if block_id not in ids)
    response = client.post(
        f"/api/session/{session_id}/dossier/block/{absent}/react",
        json={"action": "hit"},
    )
    assert response.status_code == 404
    assert "не подтверждён" in response.json()["detail"]
