"""Апгрейд 3/3: Агент 5 — защита памяти от эхо-ловушек, отсечённых гипотез и надуманных противоречий."""

from __future__ import annotations

import json

from backend.app import store
from backend.app.schemas import ConstraintEntry, DossierInteraction, MemoryPatch, OpenAnswerRead, SessionFile
from backend.app.services import memory_flow, profile_engine, prompts
from backend.tests.conftest import CAREER_QUERY

UNDERSTATEMENT_RE = memory_flow.UNDERSTATEMENT_RE


# ─────────────────────────────── фикстуры-сценарии ───────────────────────────────


def _diagnose(client) -> tuple[str, dict]:
    started = client.post("/api/session/start", json={"query": CAREER_QUERY}).json()
    session_id = started["session_id"]
    calibrated = client.post(
        f"/api/session/{session_id}/calibrate",
        json={"selected_chips": {}, "optional_answers": {}, "skipped": True},
    ).json()
    initial = client.post(f"/api/session/{session_id}/swarm/init", json={"hypotheses_count": 8}).json()
    probe = initial["probe"]
    snapshot = {
        **calibrated,
        "hypotheses_count": 8,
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


def _dossier(client, session_id: str, snapshot: dict) -> dict:
    response = client.post(f"/api/session/{session_id}/dossier/generate", json={"session_snapshot": snapshot})
    assert response.status_code == 200, response.text
    return response.json()


def _consolidate(client, session_id: str) -> dict:
    response = client.post(f"/api/session/{session_id}/memory/consolidate", json={})
    assert response.status_code == 200, response.text
    return response.json()


def _session_with_dossier(client) -> SessionFile:
    session_id, snapshot = _diagnose(client)
    _dossier(client, session_id, snapshot)
    return store.load_session(session_id)


def _quiet_session(client) -> SessionFile:
    """Сессия без сопротивления и без признания «шагов нет»: рациональная дилемма."""
    session = _session_with_dossier(client)
    return session.model_copy(deep=True)


def _with_excluded_title(session: SessionFile, title: str = "Решение уже тайно принято") -> SessionFile:
    swarm = list(session.hypotheses_swarm)
    target = swarm[0].model_copy(update={"status": "eliminated", "title": title, "weight": 0.05})
    return session.model_copy(update={"hypotheses_swarm": [target, *swarm[1:]]})


def _with_chip_refinement(session: SessionFile) -> SessionFile:
    """Чипс «никакого сигнала» + дословный факт «30 показов, 0 оплат»; срез атрибуции молчит."""
    context = session.final_context_payload.model_copy(deep=True)
    context.confirmed_constraints = [
        *context.confirmed_constraints,
        ConstraintEntry(
            parameter_id="demand_signal",
            parameter="Сигнал спроса",
            answers=["никакого сигнала"],
            source="calibration",
            signal_source="APPROXIMATE_UI_CHIP",
        ),
    ]
    context.open_answers = [
        *context.open_answers,
        OpenAnswerRead(
            question_id="q_demand",
            question="Что показал рынок?",
            answer="30 показов, 3 юзера, 0 оплат",
            probes="один зонд",
            read="дословный факт",
        ),
    ]
    quiet_swarm = [
        hypothesis.model_copy(update={"weight": 0.20, "previous_weight": 0.20, "status": "active"})
        if hypothesis.slice == "attribution_and_illusions"
        else hypothesis
        for hypothesis in session.hypotheses_swarm
    ]
    return session.model_copy(update={"final_context_payload": context, "hypotheses_swarm": quiet_swarm})


# ─────────────────────── 1. входной пакет Агента 5 ───────────────────────


def test_agent5_prompt_carries_radar_hierarchy_and_signal_sources(client):
    session = _session_with_dossier(client)
    prompt = prompts.agent5_user_prompt(
        session.final_context_payload,
        store.load_profile(),
        session.hypotheses_swarm,
        session.probes_history,
        session.diagnosis_summary,
        session.dossier,
        raw_query=session.raw_query,
    )
    assert "## РАДАР: ИЕРАРХИЯ ПРАВДЫ (JSON)" in prompt
    assert "CONFIRMED_FACTORS" in prompt
    assert "EXCLUDED_HYPOTHESES" in prompt
    assert "final_dossier_blocks" in prompt
    assert "APPROXIMATE_UI_CHIP" in prompt
    assert "VERBATIM_USER_FACT" in prompt
    assert "refinement" in prompt
    assert "verbatim_with_numbers" in prompt
    assert "chip_refinement_signal" in prompt
    assert "Уточнение чипса — не искажение" in prompt
    assert "Противоречия и слепые пятна опциональны" in prompt

    eliminated = [h for h in session.hypotheses_swarm if h.status == "eliminated"]
    if eliminated:
        payload = json.loads(prompts._memory_truth_payload(session.hypotheses_swarm))
        assert all("description" not in item for item in payload["EXCLUDED_HYPOTHESES"])


def test_memory_consolidator_md_forbids_echo_and_pins_truth():
    text = prompts.agent5_system_prompt()
    assert "Эхо-ловушка чипсов" in text
    assert "EXCLUDED_HYPOTHESES" in text
    assert "`contradiction_ops: []`" in text or "contradiction_ops: []" in text
    assert "trait_ops: []" in text
    assert "объективном поведенческом разрыве" in text
    assert "найм" in text  # запрет предметной лексики сохранён


# ─────────────────────── 2. отсечённые гипотезы не попадают в память ───────────────────────


def test_excluded_hypothesis_never_reaches_memory(client):
    session = _with_excluded_title(_quiet_session(client))
    base = store.load_profile()
    patch = MemoryPatch.model_validate(
        {
            "trait_ops": [
                {"op": "add", "label": "Склонен считать, что решение уже тайно принято", "reason": "сессия"}
            ],
            "contradiction_ops": [
                {
                    "op": "add",
                    "declared": "Решение уже тайно принято",
                    "observed_pattern": "За сессию ни одного шага",
                    "defense_mechanism": "Отсрочка",
                    "reason": "сессия",
                }
            ],
            "blind_spot_ops": [
                {"op": "add", "domain": "карьера", "hypothesis": "Решение уже тайно принято", "reason": "сессия"}
            ],
            "learnings_summary": ["Стало ясно, что решение уже тайно принято."],
        }
    )
    cleaned, warnings = memory_flow.sanitize_patch(patch, session, base)

    assert cleaned.trait_ops == []
    assert cleaned.contradiction_ops == []
    assert cleaned.blind_spot_ops == []
    assert cleaned.learnings_summary == []
    assert sum("снятую Радаром" in warning for warning in warnings) >= 3


def test_confirmed_factor_is_not_filtered(client):
    session = _quiet_session(client)
    base = store.load_profile()
    confirmed = [
        h
        for h in session.hypotheses_swarm
        if h.status in ("confirmed", "winner") or h.weight >= 0.55
    ]
    assert confirmed, "в сессии должен быть подтверждённый фактор"
    label = f"Склонен удерживать напряжение вокруг темы: {confirmed[0].title}"[:200].rstrip()
    patch = MemoryPatch.model_validate({"trait_ops": [{"op": "add", "label": label, "reason": "подтверждено"}]})
    cleaned, warnings = memory_flow.sanitize_patch(patch, session, base)
    assert cleaned.trait_ops, warnings


# ─────────────────────── 3. уточнение чипса — не искажение ───────────────────────


def test_chip_refinement_is_not_a_trait_or_contradiction(client):
    session = _with_chip_refinement(_quiet_session(client))
    base = store.load_profile()
    patch = MemoryPatch.model_validate(
        {
            "trait_ops": [
                {"op": "add", "label": "Склонен занижать достигнутые результаты", "reason": "чипс vs текст"}
            ],
            "contradiction_ops": [
                {
                    "op": "add",
                    "declared": "Говорил, что сигнала нет",
                    "observed_pattern": "На самом деле 30 показов",
                    "defense_mechanism": "Занижение достижений",
                    "reason": "расхождение чипса и текста",
                }
            ],
            "nuance_ops": [
                {
                    "op": "add",
                    "category": "career",
                    "fact": "Показал продукт 30 людям: 3 активных пользователя, 0 платящих",
                    "impact_weight": "high",
                    "reason": "дословный факт из открытого ответа",
                }
            ],
        }
    )
    cleaned, warnings = memory_flow.sanitize_patch(patch, session, base)

    assert cleaned.trait_ops == []
    assert cleaned.contradiction_ops == []
    assert len(cleaned.nuance_ops) == 1, "уточнённый факт обязан попасть в память"
    assert any("уточнение чипса" in warning for warning in warnings)
    assert UNDERSTATEMENT_RE.search("Склонен занижать достигнутые результаты")


def test_chip_refinement_guard_needs_numbers_in_verbatim(client):
    session = _quiet_session(client)
    context = session.final_context_payload.model_copy(deep=True)
    context.confirmed_constraints = [
        *context.confirmed_constraints,
        ConstraintEntry(
            parameter_id="demand_signal",
            parameter="Сигнал спроса",
            answers=["никакого сигнала"],
            source="calibration",
            signal_source="APPROXIMATE_UI_CHIP",
        ),
    ]
    context.open_answers = [
        *context.open_answers,
        OpenAnswerRead(
            question_id="q_soft",
            question="Что показал рынок?",
            answer="пока не показывал",
            probes="один зонд",
            read="без чисел",
        ),
    ]
    session = session.model_copy(update={"final_context_payload": context})
    assert memory_flow._chip_refinement_signal(session) is False


# ─────────────────────── 4. противоречие — только по объективному разрыву ───────────────────────


def _contradiction_patch() -> MemoryPatch:
    return MemoryPatch.model_validate(
        {
            "contradiction_ops": [
                {
                    "op": "add",
                    "declared": "Хочу начать действовать",
                    "observed_pattern": "За год ни одного проверяемого шага",
                    "defense_mechanism": "Объяснение вместо действия",
                    "reason": "цель против отсутствия шагов",
                }
            ]
        }
    )


def test_rational_dilemma_does_not_force_contradiction(client):
    session = _quiet_session(client)
    assert memory_flow.behavioral_gap_evidence(session) is False
    cleaned, warnings = memory_flow.sanitize_patch(_contradiction_patch(), session, store.load_profile())
    assert cleaned.contradiction_ops == []
    assert any("объективного поведенческого разрыва" in warning for warning in warnings)


def test_resistance_keeps_contradiction(client):
    session = _quiet_session(client)
    block = next(
        (block for block in session.dossier.blocks if block.id == "self_deception"),
        next(block for block in session.dossier.blocks if block.id != "verdict"),
    )
    challenge = profiles_challenge(block)
    session = session.model_copy(
        update={
            "dossier": session.dossier.model_copy(
                update={
                    "blocks": [
                        b.model_copy(update={"interactions": [*b.interactions, challenge]})
                        if b.id == block.id
                        else b
                        for b in session.dossier.blocks
                    ]
                }
            )
        }
    )
    assert memory_flow.behavioral_gap_evidence(session) is True
    cleaned, _ = memory_flow.sanitize_patch(_contradiction_patch(), session, store.load_profile())
    assert len(cleaned.contradiction_ops) == 1


def profiles_challenge(block):
    return DossierInteraction(
        type="challenge",
        user_note="Просто сейчас не мой этап",
        strategist_reply="Позиция держится: в сессии нет ни одного шага.",
        updated_content=None,
        mode="resistance",
    )


def test_reinforce_without_evidence_is_dropped(client):
    session = _quiet_session(client)
    patch = MemoryPatch.model_validate(
        {"contradiction_ops": [{"op": "reinforce", "item_id": "C1", "reason": "повторная защита"}]}
    )
    cleaned, warnings = memory_flow.sanitize_patch(patch, session, store.load_profile())
    assert cleaned.contradiction_ops == []
    assert any("объективного поведенческого разрыва" in warning for warning in warnings)


def test_empty_patch_is_a_valid_result(client):
    patch = MemoryPatch.model_validate({"trait_ops": [], "contradiction_ops": [], "blind_spot_ops": []})
    changes, warnings = profile_engine.apply_patch(store.load_profile(), patch)
    assert changes == [] and warnings == []


# ─────────────────────── 5. сквозной цикл в mock-режиме ───────────────────────


def test_end_to_end_skip_and_chip_refinement_keeps_memory_clean(client):
    """Пропуск калибровки + уточнение чипса свободным текстом: факт записан, психология не выдумана."""
    query = "Хочу уйти из найма и делать свой продукт, но третий год не могу начать."
    started = client.post("/api/session/start", json={"query": query}).json()
    session_id = started["session_id"]
    calibrated = client.post(
        f"/api/session/{session_id}/calibrate",
        json={"selected_chips": {"deadline": ["no_deadline"]}, "optional_answers": {}, "skipped": False},
    )
    assert calibrated.status_code == 200, calibrated.text
    initial = client.post(f"/api/session/{session_id}/swarm/init", json={"hypotheses_count": 16}).json()
    probe, step = initial["probe"], 1
    while True:
        payload = {"option_ids": [probe["options"][0]["id"]], "free_text": "", "nothing_fits": False}
        if step == 2:
            payload = {
                "option_ids": [],
                "free_text": "На самом деле показал 30 людям, 3 активных юзера, 0 платящих.",
                "nothing_fits": False,
            }
        answered = client.post(f"/api/session/{session_id}/probe", json=payload).json()
        if answered.get("diagnosis_summary"):
            break
        probe = answered["next_probe"]
        step += 1
        assert step <= 6

    dossier = client.post(f"/api/session/{session_id}/dossier/generate", json={}).json()["dossier"]
    first_block = dossier["blocks"][0]["id"]
    hit = client.post(f"/api/session/{session_id}/dossier/block/{first_block}/react", json={"action": "hit"})
    assert hit.status_code == 200, hit.text

    response = _consolidate(client, session_id)
    consolidation = response["consolidation"]
    assert consolidation["status"] == "applied"

    facts = " ".join(item["fact"] for item in response["profile"]["life_nuances"]).lower()
    assert "30" in facts and "показ" in facts

    contradiction_changes = [
        change for change in consolidation["applied_diff"] if change["layer"] == "contradictions_and_defenses"
    ]
    assert contradiction_changes == []

    for trait in response["profile"]["traits_and_cognitive"]:
        assert not UNDERSTATEMENT_RE.search(trait["label"]), trait["label"]

    session = store.load_session(session_id)
    assert session.memory_consolidation is not None
    assert session.memory_consolidation.last_applied_patch is not None
    summary = " ".join(session.memory_consolidation.learnings_summary).lower()
    assert "заниж" not in summary


# ─────────────────────── 6. путь live-LLM: патч проходит те же фильтры ───────────────────────


def test_live_patch_goes_through_backend_filters(client, monkeypatch):
    """Тот же код, что для live-модели: сеть подменена, фильтры памяти включены."""
    from backend.app.services import llm_client

    started = client.post(
        "/api/session/start",
        json={"query": "Хочу уйти из найма и делать свой продукт, но третий год не могу начать."},
    ).json()
    session_id = started["session_id"]
    client.post(
        f"/api/session/{session_id}/calibrate",
        json={"selected_chips": {"deadline": ["no_deadline"]}, "optional_answers": {}, "skipped": False},
    )
    initial = client.post(f"/api/session/{session_id}/swarm/init", json={"hypotheses_count": 16}).json()
    probe, step = initial["probe"], 1
    while True:
        payload = {"option_ids": [probe["options"][0]["id"]], "free_text": "", "nothing_fits": False}
        if step == 2:
            payload = {
                "option_ids": [],
                "free_text": "На самом деле показал 30 людям, 3 активных юзера, 0 платящих.",
                "nothing_fits": False,
            }
        answered = client.post(f"/api/session/{session_id}/probe", json=payload).json()
        if answered.get("diagnosis_summary"):
            break
        probe = answered["next_probe"]
        step += 1
        assert step <= 6
    dossier = client.post(f"/api/session/{session_id}/dossier/generate", json={}).json()["dossier"]
    verdict_id = dossier["blocks"][0]["id"]
    client.post(f"/api/session/{session_id}/dossier/block/{verdict_id}/react", json={"action": "hit"})

    session = store.load_session(session_id)
    eliminated = next((h.title for h in session.hypotheses_swarm if h.status == "eliminated"), None)
    violating = {
        "trait_ops": [
            {"op": "add", "label": "Склонен занижать достигнутые результаты", "reason": "чипс против текста"}
        ],
        "contradiction_ops": [
            {
                "op": "add",
                "declared": "Говорил, что сигнала нет",
                "observed_pattern": "30 показов, 0 оплат",
                "defense_mechanism": "Занижение",
                "reason": "расхождение чипса и текста",
            }
        ],
        "blind_spot_ops": (
            [{"op": "add", "domain": "карьера", "hypothesis": eliminated, "reason": "сессия"}] if eliminated else []
        ),
        "learnings_summary": [f"Стало ясно, что {eliminated}."] if eliminated else ["Стало ясно, что чипс соврал."],
    }
    fake = llm_client.LLMResult(
        data=violating,
        mode="live",
        model="stub-live",
        latency_ms=12,
        attempts=1,
        raw_text="{}",
        provider="stub",
    )
    monkeypatch.setattr(llm_client, "call_structured", lambda **kwargs: fake)

    response = client.post(f"/api/session/{session_id}/memory/consolidate", json={})
    assert response.status_code == 200, response.text

    stored = store.load_session(session_id)
    patch = stored.memory_consolidation.last_applied_patch
    assert patch is not None
    assert patch.contradiction_ops == [], "без сопротивления и признания «шагов нет» противоречие не создаётся"
    if eliminated:
        assert patch.blind_spot_ops == []
        assert all(eliminated.lower() not in line.lower() for line in patch.learnings_summary)
    labels = [op.label for op in patch.trait_ops if op.op == "add" and op.label]
    assert not any(UNDERSTATEMENT_RE.search(label) for label in labels), labels
