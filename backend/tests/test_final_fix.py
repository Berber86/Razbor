"""Финальная итерация: закрытие аномалий парадоксами, зонды 2× и целостность досье."""

from __future__ import annotations

import pytest

from backend.app import config, store
from backend.app.schemas import FinalContextPayload
from backend.app.services import dossier_plan, prompts, weight_engine
from backend.tests.conftest import CAREER_QUERY

FREE_FACT = "Помогают родители, переводят 30 тысяч в месяц, своего дохода нет"


def _start(client):
    started = client.post("/api/session/start", json={"query": CAREER_QUERY})
    assert started.status_code == 200, started.text
    session_id = started.json()["session_id"]
    calibrated = client.post(
        f"/api/session/{session_id}/calibrate",
        json={"selected_chips": {}, "optional_answers": {}, "skipped": True},
    )
    assert calibrated.status_code == 200, calibrated.text
    return session_id, calibrated.json()["final_context_payload"]


def _pass_funnel(client, session_id: str, free_text: str) -> dict:
    first = client.post(f"/api/session/{session_id}/paradox/init", json={})
    assert first.status_code == 200, first.text
    payload = first.json()
    last = payload
    for round_number in (1, 2, 3):
        answers = [
            {
                "paradox_id": item["id"],
                "selected_options": [item["options"][0]],
                "free_text": free_text if round_number == 1 and index == 0 else "",
            }
            for index, item in enumerate(payload["round"]["paradoxes"])
        ]
        submitted = client.post(
            f"/api/session/{session_id}/paradox/submit",
            json={"answers": answers, "skip_remaining": round_number == 3},
        )
        assert submitted.status_code == 200, submitted.text
        last = submitted.json()
        payload = last
        if last["completed"]:
            break
    assert last["completed"] is True
    return last


def test_paradox_synthesis_closes_anomaly_with_fact_and_leaves_only_open_gaps(client):
    session_id, original_context = _start(client)
    original_ids = {item["id"] for item in original_context["structural_anomalies"]}
    assert original_ids

    completed = _pass_funnel(client, session_id, FREE_FACT)
    resolved = completed["funnel"]["resolved_anomalies"]
    assert resolved, "фактический ответ обязан закрыть хотя бы одну аномалию"
    resolved_ids = {item["id"] for item in resolved}
    assert resolved_ids <= original_ids
    assert any(FREE_FACT in item["resolved_fact"] for item in resolved)

    session = client.get(f"/api/session/{session_id}").json()
    context = session["final_context_payload"]
    open_ids = {item["id"] for item in context["structural_anomalies"]}
    assert open_ids == original_ids - resolved_ids
    assert {item["id"] for item in context["resolved_anomalies"]} == resolved_ids
    # Закрытый факт не теряется: он либо в истинах, либо в твёрдых фактах.
    known = " ".join(context["synthesized_truths"]) + " " + " ".join(
        " ".join(entry["answers"]) for entry in context["verified_constraints"]
    )
    assert FREE_FACT in known


def test_swarm_prompt_sees_only_open_anomalies_and_a_strict_resolved_block(client):
    session_id, _ = _start(client)
    completed = _pass_funnel(client, session_id, FREE_FACT)
    session = client.get(f"/api/session/{session_id}").json()
    context = FinalContextPayload.model_validate(session["final_context_payload"])
    resolved = completed["funnel"]["resolved_anomalies"]

    prompt = prompts.agent2_user_prompt(context, store.load_profile(), 8, 2)
    assert "RESOLVED_IN_PARADOXES" in prompt
    assert "ЗАПРЕЩЕНО генерировать гипотезы" in prompt
    before, after = prompt.split("RESOLVED_IN_PARADOXES", 1)
    open_section = before.split("СТРУКТУРНЫЕ АНОМАЛИИ", 1)[-1]
    for item in resolved:
        assert item["anomaly"] not in open_section
        assert item["resolved_fact"] in after


def test_probe_limits_double_and_threshold_closes_1803_percent_case():
    assert weight_engine.probe_limits(6) == (1, 2)
    assert weight_engine.probe_limits(12) == (2, 3)
    assert weight_engine.probe_limits(18) == (2, 4)
    assert weight_engine.ELIMINATION_THRESHOLD == 0.20
    assert weight_engine.status_for_confidence(0.1803) == "eliminated"
    assert weight_engine.status_for_confidence(0.20) == "active"


def test_plan_has_no_duplicate_root_reframing_and_hidden_context_needs_confirmed_065():
    from backend.app.schemas import SwarmHypothesis

    def hypothesis(weight: float, status: str) -> SwarmHypothesis:
        return SwarmHypothesis(
            id="H02",
            slice="hidden_payoff",
            title="Скрытый перенос",
            description="Механизм с подтверждением.",
            initial_priority=7,
            weight=weight,
            previous_weight=weight,
            status=status,
        )

    plan = dossier_plan.block_plan([])
    assert "root_reframing" not in plan
    assert "failure_modes" in plan
    assert "hidden_context" not in dossier_plan.block_plan([hypothesis(0.80, "active")])
    assert "hidden_context" not in dossier_plan.block_plan([hypothesis(0.64, "confirmed")])
    assert "hidden_context" in dossier_plan.block_plan([hypothesis(0.65, "confirmed")])


def test_agent4_prompt_enforces_one_causal_model_and_complete_leverage():
    prompt = prompts.agent4_system_prompt("dossier")
    assert "Causal Consistency Rule" in prompt
    assert "Единая каузальная модель" in prompt
    assert "Тебе кажется, что деньги сняли бы мучение выбора" in prompt
    assert "Критерий срыва" in prompt
    assert "Цена бездействия" in prompt
    assert "Стоп-лист" in prompt and "Фаза 0" in prompt and "Порог перехода" in prompt
    assert "Гипотеза с весом `< 35%` не может быть опорой рычага" in prompt
    assert "внешний источник базового ресурса" in prompt
    assert "root_reframing" in prompt  # только как прямой запрет отдельного блока
    assert "Отдельного блока `root_reframing` нет" in prompt
    assert config.agent4_max_tokens() >= 6000


def test_paradox_synthesis_contract_requires_anomaly_split(client):
    _, raw_context = _start(client)
    context = FinalContextPayload.model_validate(raw_context)
    prompt = prompts.paradox_synthesis_user_prompt(context, store.load_profile(), [], False)
    assert "resolved_anomalies" in prompt
    assert "new_open_anomalies" in prompt
    assert "resolved_fact" in prompt
    static = config.PARADOX_SYNTHESIS_FILE.read_text(encoding="utf-8")
    assert "resolved_anomalies" in static
    assert "new_open_anomalies" in static


def test_mock_swarm_and_probe_do_not_replay_resolved_fact_as_unknown(client):
    session_id, _ = _start(client)
    _pass_funnel(client, session_id, FREE_FACT)
    started = client.post(f"/api/session/{session_id}/swarm/init", json={"hypotheses_count": 6})
    assert started.status_code == 200, started.text
    payload = started.json()
    visible = " ".join(
        f"{item['title']} {item['description']}" for item in payload["hypotheses_swarm"]
    )
    assert "Доход ноль только на бумаге" not in visible
    assert "Сначала рушится база" not in visible
    probe = " ".join(option["label"] for option in payload["probe"]["options"])
    assert "Доход ноль только на бумаге" not in probe
    assert "Сначала рушится база" not in probe
    assert "цена выхода" in visible or "цена выхода" in probe


ROADMAP = (
    "### Стоп-лист — что заморозить прямо сейчас\n"
    "Основной вопрос заморожен до закрытия фундамента.\n\n"
    "### Фаза 0 — Разблокировка фундамента (2–6 недель)\n"
    "Один разговор о доходе с суммой и датой.\n"
    "**Порог перехода:** подтверждённый доход покрывает базовые расходы.\n\n"
    "### Фаза 1 — Основной стратегический маневр (1–3 месяца)\n"
    "Запуск основного механизма.\n\n"
    "### Первый открывающий шаг (48 часов – 7 дней)\n"
    "Назначь разговор и зафиксируй дату.\n"
    "**Критерий срыва:** разговор не состоялся или прозвучало «позже».\n"
    "**Цена бездействия:** через 3–6 месяцев запас закончится."
)


def test_leverage_validator_requires_four_sections_and_phase_order():
    from backend.app.services.dossier_generator import Agent4ContractError, _validate_leverage

    _validate_leverage("Рычаг: Стоп-лист, Фаза 0 и первый шаг", ROADMAP)
    with pytest.raises(Agent4ContractError, match="Фаза 0"):
        _validate_leverage("Рычаг", ROADMAP.replace("### Фаза 0", "### Подготовка"))
    with pytest.raises(Agent4ContractError, match="Порог перехода"):
        _validate_leverage("Рычаг", ROADMAP.replace("**Порог перехода:**", "Когда-нибудь:"))
    with pytest.raises(Agent4ContractError, match="Фаза 1|порядок"):
        _validate_leverage("Рычаг", ROADMAP.replace("### Фаза 1", "### Фаза 0 повтор"))


def test_leverage_validator_rejects_promised_but_missing_second_step():
    from backend.app.services.dossier_generator import Agent4ContractError, _validate_leverage

    _validate_leverage(
        "Ход 1: разговор о деньгах; Ход 2: письменная договорённость на месяц",
        "Ход 1: разговор о деньгах. Ход 2: письменная договорённость на месяц.\n\n" + ROADMAP,
    )
    with pytest.raises(Agent4ContractError, match="Ход 2"):
        _validate_leverage(
            "Ход 1: разговор о деньгах; Ход 2: письменная договорённость на месяц",
            "Ход 1: разговор о деньгах.\n\n" + ROADMAP,
        )


def test_mock_dossier_leverage_treats_resolved_fact_as_known_and_keeps_both_steps(client):
    session_id, _ = _start(client)
    _pass_funnel(client, session_id, FREE_FACT)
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
            break
        probe = state["next_probe"]
        assert probe is not None
    else:
        raise AssertionError("воронка зондов не остановилась")

    generated = client.post(f"/api/session/{session_id}/dossier/generate", json={})
    assert generated.status_code == 200, generated.text
    leverage = next(item for item in generated.json()["dossier"]["blocks"] if item["id"] == "leverage_action")
    content = leverage["content"]
    assert FREE_FACT in content
    assert "Повторно спрашивать это запрещено" in content
    assert "Закрыть дыру в базовом ресурсе" not in content
    for section in ("Стоп-лист", "Фаза 0", "Порог перехода", "Фаза 1", "Первый открывающий шаг"):
        assert section in content
    assert "Критерий срыва" in content
    assert "Цена бездействия" in content
    assert "48 часов" in content
    assert content.index("Стоп-лист") < content.index("Фаза 0") < content.index("Порог перехода")
    assert content.index("Порог перехода") < content.index("Фаза 1")
