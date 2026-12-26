"""Fail-open: смысловые эвристики не роняют пайплайн и не запускают LLM-ретрай."""

from __future__ import annotations

from backend.app.schemas import (
    Completeness,
    ConstraintEntry,
    FinalContextPayload,
    StructuralAnomaly,
    UserProfile,
)
from backend.app.services import info_gain_selector, llm_client, paradox_investigator, swarm_generator

PROTOTYPE_QUERY = (
    "Мой продукт — прототип. Польза от него видна, только если человек потратит "
    "на него по 10 минут в день три дня подряд. Как понять, стоит ли его запускать?"
)

PROTOTYPE_FACT = "Польза прототипа видна лишь после 10 минут в день три дня подряд"


def _context() -> FinalContextPayload:
    return FinalContextPayload(
        situation_framing="домен: продукт; тупик: прототип не проверен; ставки: время",
        domain="career",
        stuck_type="execution_stall",
        urgency="medium",
        verified_constraints=[
            ConstraintEntry(
                parameter="Продукт",
                parameter_id="query_1",
                answers=[PROTOTYPE_FACT],
                source="query",
                signal_source="VERBATIM_USER_FACT",
                answered=True,
            )
        ],
        structural_anomalies=[
            StructuralAnomaly(
                id="prototype_unmeasured",
                anomaly="Прототип есть, но ценность требует трёхдневного входа и ни разу не измерена",
                why_it_matters="Без замера удержания решение о запуске строится на вере, а не на факте",
            )
        ],
        completeness=Completeness(score=50, level="medium", skipped=True, summary="калибровка пропущена"),
    )


def _result(payload: dict) -> llm_client.LLMResult:
    return llm_client.LLMResult(
        data=payload,
        mode="mock",
        model="test-model",
        latency_ms=1,
        attempts=1,
        raw_text="{}",
    )


def _start_and_calibrate(client) -> str:
    started = client.post("/api/session/start", json={"query": PROTOTYPE_QUERY})
    assert started.status_code == 200, started.text
    session_id = started.json()["session_id"]
    calibrated = client.post(
        f"/api/session/{session_id}/calibrate",
        json={"selected_chips": {}, "optional_answers": {}, "skipped": True},
    )
    assert calibrated.status_code == 200, calibrated.text
    return session_id


def test_prototype_ten_minutes_three_days_passes_swarm_first_time(client):
    """Факт «10 минут × 3 дня» не пересказан рой не падает и не уходит в ретрай."""
    session_id = _start_and_calibrate(client)
    response = client.post(f"/api/session/{session_id}/swarm/init", json={"hypotheses_count": 12})
    assert response.status_code == 200, response.text
    payload = response.json()
    assert len(payload["hypotheses_swarm"]) == 12
    assert payload["llm"][0]["attempts"] == 1
    assert [h["id"] for h in payload["hypotheses_swarm"]] == [f"H{i:02d}" for i in range(1, 13)]


def test_agent2_accepts_fewer_extra_duplicates_and_unknown_slices():
    model = swarm_generator._model_for(12)
    drafts = [
        {
            "slice": "unknown_slice" if index == 1 else "strategy_and_mechanics",
            "title": "Одинаковый заголовок про механизм, который удерживает тупик" if index < 3 else f"Версия {index}",
            "description": "Короткое описание.",
            "initial_priority": 99 if index == 4 else 5,
        }
        for index in range(14)
    ]
    parsed = model.model_validate({"swarm_note": "без квот", "hypotheses": drafts})
    assert len(parsed.hypotheses) == 14
    assert parsed.hypotheses[1].slice == "strategy_and_mechanics"
    assert parsed.hypotheses[4].initial_priority == 10


def test_swarm_generate_does_not_retry_on_semantic_content(monkeypatch):
    calls: list[dict] = []

    def fake_call_structured(**kwargs):
        calls.append(kwargs)
        drafts = [
            {
                "slice": "strategy_and_mechanics",
                "title": PROTOTYPE_FACT if index == 0 else f"Версия {index} объясняет механизм и его последствие",
                "description": "Коротко.",
                "initial_priority": 5,
            }
            for index in range(10)
        ]
        return _result({"swarm_note": "рой как есть", "hypotheses": drafts})

    monkeypatch.setattr(llm_client, "call_structured", fake_call_structured)
    swarm, _, note = swarm_generator.generate(
        _context(), UserProfile(user_id="fail-open"), 12, settings=None
    )

    assert len(calls) == 1, "смысловые замечания не должны запускать повторный LLM-вызов"
    assert len(swarm) == 10
    assert [item.id for item in swarm] == [f"H{i:02d}" for i in range(1, 11)]
    # Гипотезу, которая лексически пересекается с фактом, не выбрасываем и не переписываем:
    # она сохраняется как версия для анализа причин этого факта.
    assert swarm[0].title == PROTOTYPE_FACT
    assert any("10 минут" in item.title for item in swarm)
    assert note == "рой как есть"


def test_paradox_round_accepts_wrong_count_and_short_content():
    draft = paradox_investigator.ParadoxRoundDraft.model_validate(
        {
            "round_number": 2,
            "paradoxes": [
                {"id": "p1", "title": "", "question": "", "options": ["Первый механизм", "Первый механизм"]},
                {"id": "p1", "title": "Второй", "question": "Почему так?", "options": []},
            ],
        }
    )
    round_item = paradox_investigator._sanitize_round(draft, 1)
    assert round_item.round_number == 1
    assert len(round_item.paradoxes) == 2
    assert round_item.paradoxes[0].title == "Парадокс 1"
    assert round_item.paradoxes[0].question
    assert [item.id for item in round_item.paradoxes] == ["p1", "p1_x"]


def test_probe_with_two_cards_falls_back_to_swarm_formulations():
    from backend.app.schemas import Agent3ProbeOutput, ProbeOption, SwarmHypothesis

    swarm = [
        SwarmHypothesis(
            id=f"H{i:02d}",
            slice="strategy_and_mechanics",
            title=f"Версия {i} описывает механизм, который удерживает текущий тупик",
            description="Описание",
            weight=0.4,
            previous_weight=0.4,
        )
        for i in range(1, 4)
    ]
    output = Agent3ProbeOutput(
        probe_type="provocation_cards",
        question="",
        options=[
            ProbeOption(id="one", label="Первая карточка"),
            ProbeOption(id="two", label="Вторая карточка"),
        ],
    )
    probe = info_gain_selector._build_probe(output, swarm, step=1)
    assert len(probe.options) == 3
    assert probe.question
    assert all(option.id and option.label for option in probe.options)
    assert set(probe.target_hypothesis_ids).issubset({item.id for item in swarm})


def test_strategy_generate_accepts_single_short_route(monkeypatch):
    from backend.app.schemas import (
        DiagnosisSummary,
        StrategyArchitectOutput,
        StrategyRoute,
    )
    from backend.app.services import strategy_generator

    output = StrategyArchitectOutput(
        hard_constraints_summary=[],
        routes=[StrategyRoute(id="R1", title="Коротко", core_mechanism="Мало", feasibility_verdict="viable_now")],
    )
    monkeypatch.setattr(strategy_generator, "_call_agent6", lambda *args, **kwargs: (output, _result({})))
    diagnosis = DiagnosisSummary(status="max_probes_reached", reason="тест", probes_used=2, active_left=2)
    space, _, note = strategy_generator.generate(_context(), UserProfile(user_id="fail-open"), [], diagnosis)
    assert len(space.routes) == 1
    assert space.routes[0].title == "Коротко"
    assert space.hard_constraints_summary == []
    assert "Собрано маршрутов: 1" in note


def test_memory_patch_over_limit_and_without_reason_is_soft(caplog):
    from backend.app.schemas import MemoryPatch
    from backend.app.services import memory_consolidator

    ops = [{"op": "reinforce", "item_id": f"T{i}"} for i in range(memory_consolidator.MAX_OPERATIONS + 1)]
    patch = MemoryPatch.model_validate({"trait_ops": ops})
    warnings = memory_consolidator.patch_warnings(patch)
    assert len(warnings) == 2
    assert any("reason" in item for item in warnings)
    assert any("мягком лимите" in item for item in warnings)
