"""Фикс 1/3: рамка реальности, структурные аномалии и срез «корень / смена рамки»."""

from __future__ import annotations

from backend.app.schemas import (
    Completeness,
    ConstraintEntry,
    FinalContextPayload,
    SelfReportedAdmission,
    StructuralAnomaly,
    SwarmHypothesisDraft,
)
from backend.app.services import prompts, structural_detector, swarm_generator
from backend.tests.conftest import CAREER_QUERY

FACADE_QUERY = (
    "Хочу уйти из найма и делать свой продукт, но третий год не могу начать. Сам понимаю, что откладываю. "
    "Доход ноль, платим аренду, на мне жена и двое детей. Верю, что потом будет рывок."
)

ROOT = "root_reframing"
OTHER_SLICES = ("strategy_and_mechanics", "cognitive_trap", "hidden_payoff")


# ───────────────────────── 1. правила без LLM ─────────────────────────


def test_income_zero_with_dependents_is_structural_anomaly():
    anomalies = structural_detector.detect_anomalies("Доход ноль, платим аренду, на мне жена и двое детей.")
    kinds = {item.kind for item in anomalies}
    assert "unexplained_survival" in kinds
    item = next(a for a in anomalies if a.kind == "unexplained_survival")
    assert item.id == "income_zero_with_obligations"
    assert item.severity == "high"
    assert "за чей счёт" in item.anomaly


def test_abstract_plan_without_mechanism_is_caught():
    anomalies = structural_detector.detect_anomalies("Хочу свой проект, верю, что потом будет рывок.")
    assert any(a.kind == "abstract_plan" for a in anomalies)


def test_mechanism_disarms_abstract_plan_rule():
    anomalies = structural_detector.detect_anomalies(
        "Хочу свой проект, верю, что потом будет рывок: оффер есть, клиент подписал договор на 300 тыс ₽."
    )
    assert not any(a.kind == "abstract_plan" for a in anomalies)


def test_declared_problem_over_broken_foundation():
    anomalies = structural_detector.detect_anomalies("Хочу уйти из найма, но выгорел и сил нет совсем.")
    item = next(a for a in anomalies if a.kind == "broken_foundation")
    assert item.severity == "high"
    assert "фундамент" in item.why_it_matters


def test_rule_always_returns_at_least_one_anomaly():
    anomalies = structural_detector.detect_anomalies("Не понимаю, что делать с командой.")
    assert anomalies and anomalies[0].id == "unverified_request_frame"


def test_detect_admissions_pulls_self_reported_theses():
    admissions = structural_detector.detect_admissions(
        "Сам понимаю, что откладываю. Признаю, что боюсь провала."
    )
    theses = " ".join(item.thesis.lower() for item in admissions)
    assert "откладыва" in theses and "боюсь" in theses
    assert all(item.source == "query" for item in admissions)


def test_merge_does_not_duplicate_and_respects_cap():
    base = structural_detector.detect_anomalies(FACADE_QUERY)
    merged = structural_detector.merge_anomalies(base, base)
    assert len(merged) == len(base)
    assert len(structural_detector.merge_anomalies(base * 5, base * 5)) <= 5

    admissions = structural_detector.detect_admissions("Сам понимаю, что откладываю.")
    assert len(structural_detector.merge_admissions(admissions * 5, admissions * 5)) <= 5


def test_detect_query_facts_names_frame_parameters():
    facts = structural_detector.detect_query_facts(FACADE_QUERY)
    parameters = {parameter for parameter, _ in facts}
    assert "Доход" in parameters
    assert any("Доход ноль" in sentence for _, sentence in facts)


# ───────────────────────── 2. payload: рамка реальности ─────────────────────────


def _start(client, query: str) -> dict:
    started = client.post("/api/session/start", json={"query": query}).json()
    return started


def _calibrate_skipped(client, session_id: str) -> dict:
    response = client.post(
        f"/api/session/{session_id}/calibrate",
        json={"selected_chips": {}, "optional_answers": {}, "skipped": True},
    )
    assert response.status_code == 200, response.text
    return response.json()


def test_payload_separates_verified_frame_from_hypotheses(client):
    started = _start(client, FACADE_QUERY)
    session = _calibrate_skipped(client, started["session_id"])
    payload = session["final_context_payload"]

    frame = payload["verified_constraints"]
    assert frame, "рамка реальности не может быть пустой на явных фактах"
    assert all(entry["answered"] for entry in frame)
    assert {"query", "profile"} & {entry["source"] for entry in frame}
    assert any("Доход ноль" in " ".join(entry["answers"]) for entry in frame)

    facts = " ".join(" ".join(entry["answers"]) for entry in frame)
    assert "Хочу уйти из найма" not in facts, "намерение не становится фактом рамки"

    anomaly_ids = {item["id"] for item in payload["structural_anomalies"]}
    assert "income_zero_with_obligations" in anomaly_ids

    admissions = payload["self_reported_admissions"]
    assert any("откладыва" in item["thesis"].lower() for item in admissions)

    notes = " ".join(payload["handoff_notes"])
    assert "АНТИ-ПОПУГАЙ" in notes
    assert "СТРУКТУРНЫЕ АНОМАЛИИ" in notes


def test_old_sessions_without_frame_still_load(client):
    """Восстановленная сессия без новых полей не должна падать: остаются дефолты."""
    started = _start(client, CAREER_QUERY)
    session = _calibrate_skipped(client, started["session_id"])
    payload = FinalContextPayload.model_validate(session["final_context_payload"])
    assert payload.verified_constraints == [] or all(c.answered for c in payload.verified_constraints)
    assert isinstance(payload.structural_anomalies, list)


# ───────────────────────── 3. промпт Агента 2 ─────────────────────────


def _context() -> FinalContextPayload:
    return FinalContextPayload(
        situation_framing="домен: карьера; тупик: застрял; ставки: семья",
        domain="career",
        stuck_type="execution_stall",
        urgency="medium",
        confirmed_constraints=[
            ConstraintEntry(
                parameter="Доход",
                parameter_id="query_1",
                answers=["Доход ноль, платим аренду, на мне жена и двое детей"],
                source="query",
                signal_source="VERBATIM_USER_FACT",
                answered=True,
                note=None,
            )
        ],
        verified_constraints=[
            ConstraintEntry(
                parameter="Доход",
                parameter_id="query_1",
                answers=["Доход ноль, платим аренду, на мне жена и двое детей"],
                source="query",
                signal_source="VERBATIM_USER_FACT",
                answered=True,
                note=None,
            )
        ],
        self_reported_admissions=[
            SelfReportedAdmission(thesis="Сам понимаю, что откладываю", evidence="Сам понимаю, что откладываю")
        ],
        structural_anomalies=[
            StructuralAnomaly(
                id="income_zero_with_obligations",
                anomaly="Доход нулевой при аренде и иждивенцах: непонятно, за чей счёт живёт семья",
                why_it_matters="Неизвестен источник выживания, любой план строится на воздухе",
                severity="high",
                kind="unexplained_survival",
            )
        ],
        completeness=Completeness(score=40, level="low", skipped=True, summary="калибровка пропущена"),
    )


def test_agent2_prompt_carries_three_hard_blocks():
    from backend.app.schemas import UserProfile

    text = prompts.agent2_user_prompt(_context(), UserProfile(user_id="test-frame"), total_count=8, per_slice=2)
    assert "РАМКА РЕАЛЬНОСТИ" in text
    assert "УЖЕ НАЗВАНО" in text
    assert "СТРУКТУРНЫЕ АНОМАЛИИ" in text
    assert "Доход ноль" in text
    assert "откладываю" in text
    assert ROOT in text
    assert "economics_and_resources" in text
    assert "root_anomaly_and_reframing" not in text
    assert "per_slice" not in text


# ─────────────────── 4. смысловой контракт роя: замечания → LLM-retry ───────────────────


def _draft(slice_name: str, title: str, description: str, mechanism: str = "проверка") -> SwarmHypothesisDraft:
    return SwarmHypothesisDraft(
        slice=slice_name,
        title=title,
        description=description,
        mechanism=mechanism,
        observable_signal="что-то изменится в ответах",
        disconfirming_evidence="если не подтвердится",
        initial_priority=5,
    )


def test_restated_fact_is_semantic_issue_not_replaced_by_template():
    context = _context()
    drafts = swarm_generator._normalize_drafts(
        [
            _draft(ROOT, "Доход ноль", "Доход ноль, платим аренду, на мне жена и двое детей"),
            _draft(ROOT, "Корень выше", "Корень может быть раньше темы: проверяется аномалия доходов"),
            _draft(OTHER_SLICES[0], "Стратегия без шага", "Нет первого шага и механизма"),
            _draft(OTHER_SLICES[1], "Оценка", "Переоценка готовности"),
            _draft(OTHER_SLICES[2], "Скрытое", "Вторичная выгода отсрочки"),
        ]
    )
    issues = swarm_generator._draft_issues(drafts, context, per_slice=2)
    assert any("пересказ установленного факта" in note for note in issues)
    assert not hasattr(swarm_generator, "_fallback_draft")
    assert all("и это удерживает текущий тупик" not in draft.title for draft in drafts)


def test_parroting_own_admission_is_semantic_issue():
    context = _context()
    drafts = swarm_generator._normalize_drafts(
        [
            _draft(ROOT, "Аномалия выживания", "Проверяется аномалия: за чей счёт живёт семья"),
            _draft(ROOT, "Корень рамки", "Корень запроса может быть в другом месте"),
            _draft(OTHER_SLICES[0], "Механика", "Нет первого проверяемого шага"),
            _draft(OTHER_SLICES[1], "Откладываю", "Сам понимаю, что откладываю и ничего не делаю"),
            _draft(OTHER_SLICES[2], "Скрытое", "Вторичная выгода отсрочки"),
        ]
    )
    issues = swarm_generator._draft_issues(drafts, context, per_slice=2)
    assert any("попугайство собственных слов" in note for note in issues)


def test_root_slice_without_anomaly_attack_is_semantic_issue():
    context = _context()
    drafts = swarm_generator._normalize_drafts(
        [_draft(ROOT, f"Версия {index}", "Общая гипотеза без привязки к фактам") for index in range(4)]
        + [
            _draft(OTHER_SLICES[0], "Механика", "Нет первого шага"),
            _draft(OTHER_SLICES[1], "Оценка", "Переоценка готовности"),
            _draft(OTHER_SLICES[2], "Скрытое", "Вторичная выгода"),
        ]
    )
    issues = swarm_generator._draft_issues(drafts, context, per_slice=4)
    assert any("ни одна гипотеза root_reframing" in note for note in issues)


# ───────────────────────── 5. рой из mock: первый срез — корень ─────────────────────────


def _init_swarm(client, session_id: str, count: int = 12) -> dict:
    response = client.post(f"/api/session/{session_id}/swarm/init", json={"hypotheses_count": count})
    assert response.status_code == 200, response.text
    return response.json()


def test_swarm_starts_with_root_slice_and_attacks_anomalies(client):
    started = _start(client, FACADE_QUERY)
    session = _calibrate_skipped(client, started["session_id"])
    payload = _init_swarm(client, started["session_id"], 16)
    swarm = payload["hypotheses_swarm"]

    assert payload["hypotheses_swarm"][0]["slice"] == ROOT
    assert len([h for h in swarm if h["slice"] == ROOT]) >= 1

    anomalies = session["final_context_payload"]["structural_anomalies"]
    assert anomalies
    anomaly_words = [word for word in anomalies[0]["anomaly"].lower().split() if word not in {"и", "в", "на", "не", "с", "что"}]
    attacking = [
        h
        for h in swarm
        if h["slice"] == ROOT
        and (any(word[:6] in h["description"].lower() for word in anomaly_words[:12]) or "аномали" in h["description"].lower())
    ]
    assert attacking, "корневая категория обязана атаковать открытую аномалию"

    # факты рамки не превращаются в гипотезы-открытия
    frame_text = " ".join(" ".join(c["answers"]) for c in session["final_context_payload"]["verified_constraints"])
    assert "Доход ноль" in frame_text
    assert not any(h["title"].strip().lower() == "доход ноль" for h in swarm)


# ───────────────────────── 6. совместимость со старыми сессиями ─────────────────────────


def test_legacy_slice_name_is_migrated_on_read():
    from backend.app.schemas import SwarmHypothesis

    # reality_and_resources когда-то значил «ресурсы», а не корень: ведём его в экономику.
    draft = _draft("reality_and_resources", "Старый срез", "Старое описание")
    assert draft.slice == "economics_and_resources"

    root = _draft("root_anomaly_and_reframing", "Старый корень", "Старое описание")
    assert root.slice == ROOT

    hypothesis = SwarmHypothesis.model_validate(
        {
            "id": "H01",
            "slice": "root_anomaly_and_reframing",
            "title": "Старый срез",
            "description": "Старое описание",
            "weight": 0.4,
            "previous_weight": 0.4,
        }
    )
    assert hypothesis.slice == ROOT
