"""Шаг 3/3: досье, рычаг и память строятся под выбранный маршрут.

Здесь проверяется не только наличие JSON в промпте, но и граница «риск vs защита»:
рациональная осторожность перед асимметричным ущербом не становится самообманом
и не записывается в черты личности как патология.
"""

from __future__ import annotations

from backend.app import store
from backend.app.schemas import (
    ConstraintEntry,
    MemoryPatch,
    StrategyRoute,
    StrategySpace,
    SwarmHypothesis,
)
from backend.app.services import dossier_plan, memory_flow, prompts, risk_boundary
from backend.tests.test_strategy_routes import _diagnose


def _space(*, verdict: str = "requires_blocker_zero") -> StrategySpace:
    routes = [
        StrategyRoute(
            id="R1",
            title="Сначала собрать базовый ресурс, потом менять работу",
            core_mechanism="Сначала закрыть разрыв в доходе и только потом трогать карьерную развилку.",
            what_it_buys="Снимает физическую невозможность платить по обязательствам.",
            honest_cost_and_risks="Откладывает смену работы на несколько месяцев и требует дисциплины.",
            feasibility_verdict=verdict,
            first_condition="Назвать сумму месячного дефицита и дату первого платежа.",
        ),
        StrategyRoute(
            id="R2",
            title="Локальная оптимизация малыми обратимыми шагами",
            core_mechanism="Не ломать текущую опору, а тестировать новый доход малыми обратимыми шагами.",
            what_it_buys="Даёт проверку без резкого разрыва с текущим доходом.",
            honest_cost_and_risks="Растягивает проверку и оставляет старую нагрузку.",
            feasibility_verdict="viable_now",
            first_condition="Выбрать один обратимый шаг и назначить дату проверки.",
        ),
    ]
    return StrategySpace(
        status="selected",
        hard_constraints_summary=[
            "Бывший партнёр угрожает и шантажирует; безопасность дочери под ударом",
            "Доход 0 ₽ при аренде 45 000 ₽",
        ],
        routes=routes,
        selected_route_id="R1",
        user_route_note="Без риска для дочери и без разрыва с текущей опорой",
    )


def _context_with_threat(session):
    context = session.final_context_payload
    assert context is not None
    threat = ConstraintEntry(
        parameter="Безопасность дочери",
        parameter_id="daughter_safety",
        answers=["Бывший партнёр угрожает и шантажирует; дочь нельзя оставить без присмотра"],
        source="query",
        signal_source="VERBATIM_USER_FACT",
    )
    return context.model_copy(update={"verified_constraints": [*context.verified_constraints, threat]})


def _attribution_factor() -> list[SwarmHypothesis]:
    return [
        SwarmHypothesis(
            id="H01",
            slice="cognitive_trap",
            title="Ты считаешь паузу защитой, но она уже стала способом не решать",
            description="Механизм самообмана подтверждён и держит действие в паузе.",
            weight=0.82,
            previous_weight=0.70,
            status="confirmed",
        )
    ]


def test_agent4_gets_full_route_space_and_selected_route_contract(client):
    session_id, snapshot = _diagnose(client)
    generated = client.post(
        f"/api/session/{session_id}/routes/generate", json={"session_snapshot": snapshot}
    ).json()
    route = generated["strategy_space"]["routes"][1]
    selected = client.post(
        f"/api/session/{session_id}/routes/select",
        json={"route_id": route["id"], "user_note": "Только обратимые шаги, без резкого разрыва"},
    ).json()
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

    assert "offered_routes" in prompt
    for offered in selected["strategy_space"]["routes"]:
        assert offered["title"] in prompt
    assert stored.strategy_space is not None
    assert stored.strategy_space.hard_constraints_summary[0] in prompt
    assert "Только обратимые шаги, без резкого разрыва" in prompt
    assert "почему именно выбранный маршрут атакует этот узел" in prompt
    assert "асимметричного невосполнимого ущерба" in prompt
    assert "ГРАНИЦА РИСК/ЗАЩИТА" in prompt
    assert "2–3 конкретные точки" in prompt
    assert "сделай то, что ты только что отверг" in prompt


def test_dossier_mock_builds_every_block_around_selected_route(client):
    session_id, snapshot = _diagnose(client)
    generated = client.post(
        f"/api/session/{session_id}/routes/generate", json={"session_snapshot": snapshot}
    ).json()
    route = next(item for item in generated["strategy_space"]["routes"] if item["id"] == "R2")
    client.post(
        f"/api/session/{session_id}/routes/select",
        json={"route_id": "R2", "user_note": "Начать с локального шага, без резкого разрыва"},
    )
    dossier = client.post(f"/api/session/{session_id}/dossier/generate", json={}).json()["dossier"]
    blocks = {block["id"]: block for block in dossier["blocks"]}

    assert "Почему выбран маршрут R2" in blocks["verdict"]["content"]
    assert "Стресс-тест маршрута R2" in blocks["reality_vs_strategy"]["content"]
    assert route["title"][:80] in blocks["verdict"]["content"]
    assert "без резкого разрыва" in blocks["leverage_action"]["content"]
    assert "R2" in blocks["leverage_action"]["title"]
    if "failure_modes" in blocks:
        failure = blocks["failure_modes"]["content"]
        assert "выбранный маршрут R2" in failure
        assert "2–4 недели" in failure
        assert "Страховка" in failure


def test_asymmetric_risk_removes_self_deception_and_keeps_legacy_plan(client):
    session_id, _ = _diagnose(client)
    session = store.load_session(session_id)
    context = _context_with_threat(session)
    swarm = _attribution_factor()

    legacy = dossier_plan.block_plan(swarm, store.load_profile(), context)
    assert "self_deception" in legacy

    protected = dossier_plan.block_plan(swarm, store.load_profile(), context, _space())
    assert "self_deception" not in protected
    assert "verdict" in protected and "reality_vs_strategy" in protected

    # Даже если человек выбрал обратимый локальный шаг, отказ от рискованного маршрута
    # из того же пространства — рациональная защита, а не материал для психологического блока.
    local_choice = _space().model_copy(update={"selected_route_id": "R2"})
    assert risk_boundary.asymmetric_risk_markers(context, store.load_profile(), local_choice)
    assert "self_deception" not in dossier_plan.block_plan(
        swarm, store.load_profile(), context, local_choice
    )


def test_memory_prompt_contains_route_space_and_risk_boundary(client):
    session_id, snapshot = _diagnose(client)
    generated = client.post(
        f"/api/session/{session_id}/routes/generate", json={"session_snapshot": snapshot}
    ).json()
    client.post(
        f"/api/session/{session_id}/routes/select",
        json={"route_id": "R2", "user_note": "Сначала проверить спрос, не увольняться"},
    )
    stored = store.load_session(session_id)
    assert stored.strategy_space is not None
    prompt = prompts.agent5_user_prompt(
        stored.final_context_payload,
        store.load_profile(),
        stored.hypotheses_swarm,
        stored.probes_history,
        stored.diagnosis_summary,
        stored.dossier,
        raw_query=stored.raw_query,
        funnel=stored.paradox_funnel,
        strategy_space=stored.strategy_space,
    )
    assert "ЭТАП 05: МАРШРУТЫ" in prompt
    assert "offered_routes" in prompt
    assert "Сначала проверить спрос, не увольняться" in prompt
    assert "Рациональная осторожность перед асимметричным" in prompt
    assert "«всё мимо»" in prompt
    for route in generated["strategy_space"]["routes"]:
        assert route["title"] in prompt
        assert route["core_mechanism"][:120] in prompt


def test_sanitize_patch_does_not_turn_rational_safety_into_a_trait(client):
    session_id, _ = _diagnose(client)
    stored = store.load_session(session_id)
    context = _context_with_threat(stored)
    session = stored.model_copy(
        update={"strategy_space": _space(), "final_context_payload": context}
    )
    patch = MemoryPatch.model_validate(
        {
            "trait_ops": [
                {
                    "op": "add",
                    "label": "Требует нулевого риска и называет любую угрозу паранойей",
                    "reason": "модель не различила защиту и искажение",
                }
            ],
            "nuance_ops": [
                {
                    "op": "add",
                    "category": "obligations",
                    "fact": "Бывший партнёр угрожает и шантажирует; безопасность дочери требует ограничений",
                    "impact_weight": "high",
                    "reason": "подтверждённое ограничение среды",
                }
            ],
            "contradiction_ops": [
                {
                    "op": "add",
                    "declared": "Хочет действовать",
                    "observed_pattern": "Требует полной гарантии безопасности и избегает неопределённости",
                    "defense_mechanism": "Паранойя и требование нулевого риска",
                    "reason": "ложная патологизация защиты",
                }
            ],
        }
    )
    cleaned, warnings = memory_flow.sanitize_patch(patch, session, store.load_profile())

    assert [op for op in cleaned.trait_ops if op.op == "add"] == []
    assert cleaned.contradiction_ops == []
    assert [op.fact for op in cleaned.nuance_ops if op.op == "add"] == [
        "Бывший партнёр угрожает и шантажирует; безопасность дочери требует ограничений"
    ]
    assert any("асимметричного" in warning for warning in warnings)
    assert risk_boundary.asymmetric_risk_markers(context, store.load_profile(), _space())


def test_memory_uses_route_choice_as_signal_and_records_safety_nuance(client):
    session_id, snapshot = _diagnose(client)
    client.post(
        f"/api/session/{session_id}/routes/generate", json={"session_snapshot": snapshot}
    )
    client.post(
        f"/api/session/{session_id}/routes/select",
        json={"route_id": "R3", "user_note": "Без риска для дочери и без резкого разрыва"},
    )
    dossier = client.post(f"/api/session/{session_id}/dossier/generate", json={})
    assert dossier.status_code == 200, dossier.text
    # Добавляем угрозу, которой ещё нет в профиле: она должна попасть в память
    # как ограничение среды, а не как черта личности.
    stored = store.load_session(session_id)
    assert stored.strategy_space is not None
    space = stored.strategy_space.model_copy(
        update={
            "hard_constraints_summary": [
                *stored.strategy_space.hard_constraints_summary,
                "Бывший партнёр угрожает и шантажирует; безопасность дочери под ударом",
            ]
        }
    )
    store.save_session(stored.model_copy(update={"strategy_space": space}))
    memory = client.post(f"/api/session/{session_id}/memory/consolidate", json={"force": True})
    assert memory.status_code == 200, memory.text
    changes = memory.json()["consolidation"]["applied_diff"]
    traits = [change["text"] for change in changes if change["layer"] == "traits_and_cognitive"]
    nuances = [change["text"] for change in changes if change["layer"] == "life_nuances"]
    assert any("системно" in text or "локальный обратимый" in text for text in traits)
    assert any("Средовое ограничение безопасности" in text for text in nuances)
    profile = store.load_profile()
    assert all("нулев" not in trait.label.lower() for trait in profile.traits_and_cognitive)
    assert all("парано" not in trait.label.lower() for trait in profile.traits_and_cognitive)


def test_nothing_fits_and_model_miss_do_not_create_resistance_or_contradiction(client):
    """«Всё мимо» в зонде — промах карточек, а не защита человека.

    Даже если после этого модель ошиблась в блоке досье и человек поправил её фактом,
    противоречие не создаётся: сопротивление считается только по реакции `resistance`.
    """
    session_id, _ = _diagnose(client)
    dossier = client.post(f"/api/session/{session_id}/dossier/generate", json={})
    assert dossier.status_code == 200, dossier.text
    block_ids = [block["id"] for block in dossier.json()["dossier"]["blocks"]]
    block_id = next((item for item in block_ids if item == "self_deception"), block_ids[-1])

    stored = store.load_session(session_id)
    probes = [
        step.model_copy(update={"answer": step.answer.model_copy(update={"nothing_fits": True})})
        if index == 0
        else step
        for index, step in enumerate(stored.probes_history)
    ]
    store.save_session(stored.model_copy(update={"probes_history": probes}))

    challenge = client.post(
        f"/api/session/{session_id}/dossier/block/{block_id}/react",
        json={
            "action": "challenge",
            "user_note": "На самом деле всё мимо: у меня уже есть новый факт — клиент назначил встречу на 12 января",
        },
    )
    assert challenge.status_code == 200, challenge.text
    assert challenge.json()["interaction"]["mode"] == "model_miss"

    current = store.load_session(session_id)
    evidence = memory_flow.resistance_evidence(current)
    assert evidence.challenges == 0
    assert evidence.denials == 0
    assert evidence.acknowledged is False

    memory = client.post(f"/api/session/{session_id}/memory/consolidate", json={"force": True})
    assert memory.status_code == 200, memory.text
    patch = memory.json()["consolidation"]["last_applied_patch"]
    assert patch["contradiction_ops"] == []

    profile = store.load_profile()
    assert all(item.resistance_level <= 0.20 for item in profile.contradictions_and_defenses)
