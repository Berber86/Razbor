"""Апгрейд 1/3: безквотный каузальный рой 6/12/18 и шесть свободных категорий."""

from __future__ import annotations

import json

import pytest

from backend.app import config, store
from backend.app.schemas import (
    SessionFile,
    SwarmInitRequest,
)
from backend.app.services import mock_llm, prompts, swarm_generator, weight_engine
from backend.tests.conftest import CAREER_QUERY

CATEGORIES = {
    "root_reframing",
    "economics_and_resources",
    "strategy_and_mechanics",
    "risk_and_constraints",
    "cognitive_trap",
    "hidden_payoff",
}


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


def test_scale_defaults_and_probe_limits():
    assert config.HYPOTHESES_COUNTS == (6, 12, 18)
    assert config.DEFAULT_HYPOTHESES_COUNT == 12
    assert weight_engine.probe_limits(6) == (1, 2)
    assert weight_engine.probe_limits(12) == (2, 3)
    assert weight_engine.probe_limits(18) == (2, 4)
    assert weight_engine.ELIMINATION_THRESHOLD == 0.20
    assert weight_engine.CONFIRMED_THRESHOLD == 0.72


def test_health_exposes_only_new_scale(client):
    payload = client.get("/api/health").json()
    assert payload["hypotheses_counts"] == [6, 12, 18]
    assert payload["default_hypotheses_count"] == 12
    assert payload["probe_limits"] == {"6": [1, 2], "12": [2, 3], "18": [2, 4]}


@pytest.mark.parametrize("count", [6, 12, 18])
def test_swarm_has_exact_total_and_no_equal_quota(client, count):
    session_id = _prepare(client)
    response = client.post(f"/api/session/{session_id}/swarm/init", json={"hypotheses_count": count})
    assert response.status_code == 200, response.text
    payload = response.json()
    swarm = payload["hypotheses_swarm"]
    assert payload["hypotheses_count"] == count
    assert len(swarm) == count
    assert {item["slice"] for item in swarm} <= CATEGORIES
    # распределение свободное: не обязано быть «поровну» по всем шести категориям
    assert len({item["id"] for item in swarm}) == count
    assert len({item["title"] for item in swarm}) == count


def test_agent2_schema_accepts_uneven_categories_without_quota():
    model = swarm_generator._model_for(12)
    drafts = [
        {
            "slice": "root_reframing",
            "title": f"Единственная категория держит версию номер {index} с механизмом и последствием",
            "description": "Проверяемая версия без искусственной симметрии по категориям.",
            "initial_priority": 5,
        }
        for index in range(12)
    ]
    parsed = model.model_validate({"swarm_note": "без квот", "hypotheses": drafts})
    assert len(parsed.hypotheses) == 12
    assert {item.slice for item in parsed.hypotheses} == {"root_reframing"}


def test_agent2_prompt_has_six_categories_and_no_per_slice_quota():
    from backend.app.schemas import UserProfile

    context = _minimal_context()
    text = prompts.agent2_user_prompt(context, UserProfile(user_id="quota-free"), total_count=12)
    for category in CATEGORIES:
        assert category in text
    assert "per_slice" not in text
    assert "НЕ квоты" in text
    assert "Нужно ровно 12" in text


def test_old_counts_and_slices_are_migrated_on_read():
    profile = store.view_from_profile(store.empty_profile(), "fresh")
    assert SwarmInitRequest(hypotheses_count=8, profile=profile).hypotheses_count == 12
    assert SwarmInitRequest(hypotheses_count=16, profile=profile).hypotheses_count == 12
    assert SwarmInitRequest(hypotheses_count=32, profile=profile).hypotheses_count == 12

    session = SessionFile.model_validate(
        {
            "session_id": "sess_legacy",
            "raw_query": "старая сессия",
            "hypotheses_count": 16,
            "hypotheses_swarm": [
                {
                    "id": "H01",
                    "slice": "root_anomaly_and_reframing",
                    "title": "Старый корень",
                    "description": "Старое описание",
                    "weight": 0.4,
                    "previous_weight": 0.4,
                },
                {
                    "id": "H02",
                    "slice": "attribution_and_illusions",
                    "title": "Старая атрибуция",
                    "description": "Старое описание",
                    "weight": 0.4,
                    "previous_weight": 0.4,
                },
            ],
        }
    )
    assert session.hypotheses_count == 12
    assert [item.slice for item in session.hypotheses_swarm] == ["root_reframing", "cognitive_trap"]


def test_mock_does_not_force_psychology_for_resource_case():
    """Без сигнала в профиле ресурсная проблема не выдавливается в cognitive_trap/hidden_payoff."""
    context = {
        "situation_framing": "домен: деньги; тупик: не хватает дохода на аренду",
        "domain": "finance",
        "stuck_type": "resource_exhaustion",
        "urgency": "high",
        "verified_constraints": [{"parameter": "доход", "answers": ["доход ниже аренды"]}],
        "structural_anomalies": [{"id": "a1", "anomaly": "доход не покрывает жильё"}],
        "not_provided": [],
        "self_reported_admissions": [],
        "resolved_anomalies": [],
    }
    weights = mock_llm._swarm_weight_profile(context, {})
    allocation = mock_llm._allocate_categories(12, weights)
    assert sum(allocation.values()) == 12
    assert allocation.get("cognitive_trap", 0) == 0
    assert allocation.get("hidden_payoff", 0) == 0
    assert allocation["economics_and_resources"] > allocation["root_reframing"]


def test_mock_swarm_payload_is_exact_and_free():
    context = _minimal_context()
    prompt = (
        "## ФИНАЛЬНЫЙ КОНТЕКСТ (JSON)\n"
        f"{json.dumps(context.model_dump(mode='json'), ensure_ascii=False)}\n\n"
        "## ДРУГОЕ\n"
        "total_count: 12\n"
    )
    payload = mock_llm._swarm_payload(prompt)
    hypotheses = payload["hypotheses"]
    assert len(hypotheses) == 12
    assert {item["slice"] for item in hypotheses} <= CATEGORIES
    assert len({item["title"] for item in hypotheses}) == 12


def _minimal_context():
    from backend.app.schemas import Completeness, FinalContextPayload

    return FinalContextPayload(
        situation_framing="домен: карьера; тупик: застревание; ставки: семья",
        domain="career",
        stuck_type="execution_stall",
        urgency="medium",
        completeness=Completeness(score=50, level="medium", skipped=True, summary="калибровка пропущена"),
    )
