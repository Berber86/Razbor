"""Фикс 2/3: реальное отсечение в log-odds и факт-ориентированные зонды на корень."""

from __future__ import annotations

import pytest

from backend.app.schemas import (
    Agent3ProbeOutput,
    Completeness,
    ConstraintEntry,
    FinalContextPayload,
    Probe,
    ProbeAnswer,
    ProbeOption,
    SelfReportedAdmission,
    StructuralAnomaly,
    SwarmHypothesisDraft,
)
from backend.app.services import info_gain_selector, prompts, weight_engine

SLICES = (
    "root_anomaly_and_reframing",
    "strategy_and_mechanics",
    "attribution_and_illusions",
    "hidden_context_and_payoff",
)
FACADE_QUERY = (
    "Хочу уйти из найма и делать свой продукт, но третий год не могу начать. Сам понимаю, что откладываю. "
    "Доход ноль, платим аренду, на мне жена и двое детей. Верю, что потом будет рывок."
)


def _swarm(count: int = 16, priority: int = 9):
    per_slice = count // 4
    drafts = [
        SwarmHypothesisDraft(
            slice=slice_name,
            title=f"{slice_name} версия {index}",
            description="Проверяемая гипотеза для теста воронки.",
            initial_priority=priority,
        )
        for slice_name in SLICES
        for index in range(per_slice)
    ]
    return weight_engine.build_swarm(drafts, count)


def _context() -> FinalContextPayload:
    return FinalContextPayload(
        situation_framing="домен: карьера; тупик: застревание; ставки: семья",
        domain="career",
        stuck_type="execution_stall",
        urgency="medium",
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


# ───────────────────────── 1. Логистика весов ─────────────────────────


def test_prior_is_strict_and_below_confirmed():
    assert weight_engine.INITIAL_CONFIDENCE_LOW == pytest.approx(0.255)
    assert weight_engine.INITIAL_CONFIDENCE_HIGH == pytest.approx(0.57)
    assert weight_engine.initial_confidence(9) == pytest.approx(0.535)
    assert weight_engine.initial_confidence(10) < weight_engine.CONFIRMED_THRESHOLD
    assert all(h.status == "active" for h in _swarm(16, priority=10))


def test_one_soft_refute_eliminates_and_hard_support_confirms():
    swarm = _swarm(8, priority=6)
    target, other = swarm[0], swarm[1]
    both, _ = weight_engine.apply_verdicts(swarm, {target.id: "refute_soft", other.id: "support_hard"})
    weak = next(h for h in both if h.id == target.id)
    strong = next(h for h in both if h.id == other.id)
    assert weak.status == "eliminated" and weak.weight < weight_engine.ELIMINATION_THRESHOLD
    assert strong.status == "confirmed" and strong.weight >= weight_engine.CONFIRMED_THRESHOLD


def test_second_soft_refute_finishes_a_supported_hypothesis():
    swarm = _swarm(8, priority=6)
    target = swarm[0]
    swarm, _ = weight_engine.apply_verdicts(swarm, {target.id: "support_soft"})
    assert target.status == "active"
    swarm, _ = weight_engine.apply_verdicts(swarm, {target.id: "refute_soft"})
    assert target.status == "active", "одного мягкого опровержения после поддержки недостаточно"
    swarm, _ = weight_engine.apply_verdicts(swarm, {target.id: "refute_soft"})
    assert target.status == "eliminated"


def test_stop_requires_eliminated_share_and_narrow_grey_zone():
    # 32 гипотезы: min=1, max=2 — есть место для содержательного стопа после первого зонда
    swarm = _swarm(32, priority=4)
    for hypothesis in swarm:
        hypothesis.weight, hypothesis.status = 0.1, "eliminated"
    swarm[0].weight, swarm[0].status = 0.9, "confirmed"
    swarm[1].weight, swarm[1].status = 0.5, "active"

    stop, status, reason = weight_engine.stop_decision(32, 1, swarm)
    assert stop is True and status == "completed_early"
    assert "отсечено" in reason and "серой зоне" in reason

    # серая зона узкая, но отсечено лишь 4/32 = 12.5% — воронка ещё не доказала, что работает
    fresh = _swarm(32, priority=4)
    for hypothesis in fresh[2:6]:
        hypothesis.weight, hypothesis.status = 0.1, "eliminated"
    for hypothesis in fresh[6:]:
        hypothesis.weight, hypothesis.status = 0.9, "active"  # вне серой зоны
    fresh[0].weight, fresh[0].status = 0.5, "active"
    fresh[1].weight, fresh[1].status = 0.3, "active"
    assert weight_engine.stop_decision(32, 1, fresh)[0] is False

    # отсечено 10/32 = 31% — порог 30% пройден, серая зона та же
    barely = _swarm(32, priority=4)
    for hypothesis in barely[2:12]:
        hypothesis.weight, hypothesis.status = 0.1, "eliminated"
    for hypothesis in barely[12:]:
        hypothesis.weight, hypothesis.status = 0.9, "active"
    barely[0].weight, barely[0].status = 0.5, "active"
    barely[1].weight, barely[1].status = 0.3, "active"
    assert weight_engine.stop_decision(32, 1, barely)[0] is True


def test_stop_does_not_fire_without_eliminations():
    swarm = _swarm(16, priority=4)
    swarm[0].weight, swarm[0].status = 0.9, "confirmed"
    swarm[1].weight, swarm[1].status = 0.5, "active"
    assert weight_engine.stop_decision(16, 1, swarm)[0] is False
    assert weight_engine.stop_decision(16, 2, swarm)[1] == "max_probes_reached"


# ───────────────────────── 2. Широкое обновление весов ─────────────────────────


def _cards_probe(swarm, links: list[list[str]], target: str = "H02") -> Probe:
    options = [
        ProbeOption(
            id=f"card_{index + 1}",
            label=f"Механизм {index + 1}",
            target_hypothesis_ids=ids,
            linked_hypothesis_ids=ids,
        )
        for index, ids in enumerate(links)
    ]
    return Probe(
        step=1,
        probe_type="provocation_cards",
        question="Что из этого ближе к правде?",
        why_this_split="три механизма",
        options=options,
        target_hypothesis_ids=[hid for ids in links for hid in ids],
    )


def test_cards_guard_moves_at_least_four_hypotheses():
    swarm = _swarm(16, priority=9)
    probe = _cards_probe(swarm, [[swarm[0].id], [swarm[1].id], [swarm[2].id]])
    verdicts, notes = info_gain_selector.apply_answer_guards(probe, ProbeAnswer(option_ids=["card_2"]), swarm, {})

    moved = {hid: verdict for hid, verdict in verdicts.items() if verdict != "neutral"}
    assert len(moved) >= 4, "один ответ обязан двигать минимум 4 гипотезы"
    assert verdicts[swarm[1].id] == "support_soft"
    for index in (0, 2):
        assert verdicts[swarm[index].id] == "refute_soft"
    assert any("широкое обновление" in note for note in notes)
    assert all(verdict in {"support_soft", "support_hard", "refute_soft", "refute_hard"} for verdict in moved.values())


def test_cards_guard_never_refutes_unrelated_slices():
    swarm = _swarm(16, priority=9)
    probe = _cards_probe(swarm, [[swarm[0].id], [swarm[1].id], [swarm[2].id]])
    verdicts, _ = info_gain_selector.apply_answer_guards(probe, ProbeAnswer(option_ids=["card_1"]), swarm, {})
    hidden = "hidden_context_and_payoff"
    for hypothesis in swarm:
        if hypothesis.slice == hidden:
            assert hypothesis.id not in verdicts, "независимый срез не должен страдать от чужого зонда"


def test_fork_hit_refutes_competitors_in_the_same_slice():
    swarm = _swarm(16, priority=9)
    root = [h for h in swarm if h.slice == "root_anomaly_and_reframing"]
    fork = Probe(
        step=2,
        probe_type="direct_fork",
        question="Деньги приходят из источника, который не назван?",
        why_this_split="проверяем корневую аномалию",
        options=[
            ProbeOption(id="hit", label="Попал в точку", target_hypothesis_ids=[root[0].id], linked_hypothesis_ids=[root[0].id]),
            ProbeOption(id="partial", label="Частично", target_hypothesis_ids=[root[0].id], linked_hypothesis_ids=[root[0].id]),
            ProbeOption(id="miss", label="Вообще мимо", target_hypothesis_ids=[root[0].id], linked_hypothesis_ids=[root[0].id]),
        ],
        target_hypothesis_ids=[root[0].id],
    )
    verdicts, notes = info_gain_selector.apply_answer_guards(fork, ProbeAnswer(option_ids=["hit"]), swarm, {})
    assert verdicts[root[0].id] == "support_soft"
    competitors = [h.id for h in root[1:]]
    assert all(verdicts[hid] == "refute_soft" for hid in competitors)
    assert len([v for v in verdicts.values() if v != "neutral"]) >= 4
    assert any("широкое обновление" in note for note in notes)


# ───────────────────────── 3. Детерминированный стоп-кран зондов ─────────────────────────


def _fork_output(question: str, target: str) -> Agent3ProbeOutput:
    return Agent3ProbeOutput.model_validate(
        {
            "probe_type": "direct_fork",
            "question": question,
            "why_this_split": "проверяем одну версию",
            "target_hypothesis_ids": [target],
            "options": [
                {"id": oid, "label": label, "target_hypothesis_ids": [target], "linked_hypothesis_ids": [target]}
                for oid, label in (("hit", "Попал в точку"), ("partial", "Частично"), ("miss", "Вообще мимо"))
            ],
        }
    )


def test_common_sense_fork_is_replaced_with_root_cards():
    context = _context()
    swarm = _swarm(16, priority=9)
    output = _fork_output(
        "Ты считаешь, что при нуле дохода нельзя начинать развод, пока не появятся деньги?",
        swarm[0].id,
    )
    probe = info_gain_selector._build_probe(output, swarm, 3, context, [])
    assert probe.probe_type == "provocation_cards"
    assert "нельзя" not in probe.question.lower()
    root_ids = {h.id for h in swarm if h.slice == "root_anomaly_and_reframing"}
    assert set(probe.target_hypothesis_ids) & root_ids
    assert len(probe.options) == 3


def test_early_probe_that_misses_root_is_replaced():
    context = _context()
    swarm = _swarm(16, priority=9)
    strategy = next(h for h in swarm if h.slice == "strategy_and_mechanics")
    output = _fork_output("Главное — отсутствие первого шага?", strategy.id)
    probe = info_gain_selector._build_probe(output, swarm, 1, context, [])
    root_ids = {h.id for h in swarm if h.slice == "root_anomaly_and_reframing"}
    assert probe.probe_type == "provocation_cards"
    assert set(probe.target_hypothesis_ids) & root_ids


def test_probe_stays_untouched_when_root_already_checked():
    context = _context()
    swarm = _swarm(16, priority=9)
    strategy = next(h for h in swarm if h.slice == "strategy_and_mechanics")
    root = next(h for h in swarm if h.slice == "root_anomaly_and_reframing")
    output = _fork_output("Главное — отсутствие первого шага?", strategy.id)
    history_probe = Probe(
        step=1,
        probe_type="provocation_cards",
        question="Что из этого ближе к правде?",
        why_this_split="корень",
        options=[
            ProbeOption(id=f"root_{index + 1}", label=f"Корневой механизм {index + 1}",
                        target_hypothesis_ids=[root.id], linked_hypothesis_ids=[root.id])
            for index in range(3)
        ],
        target_hypothesis_ids=[root.id],
    )
    from backend.app.schemas import ProbeStep

    history = [
        ProbeStep(
            step=1,
            probe=history_probe,
            answer=ProbeAnswer(option_ids=["root_1"]),
            read="корень проверен",
        )
    ]
    probe = info_gain_selector._build_probe(output, swarm, 2, context, history)
    assert probe.probe_type == "direct_fork"


# ───────────────────────── 4. Промпты Агента 3 ─────────────────────────


def test_agent3_system_prompt_forbids_common_sense_and_parroting():
    text = prompts.agent3_system_prompt().lower()
    assert "анти-фасад" in text
    assert "здравого смысла" in text
    assert "подушка" in text  # пример запрещённого зонда назван явно
    assert "не пережёвывай" in text
    assert "self_reported_admissions" in text
    assert "1–2" in text and "40–60%" in text


def test_agent3_verdicts_prompt_demands_breadth():
    context = _context()
    swarm = _swarm(8, priority=9)
    probe = _cards_probe(swarm, [[swarm[0].id], [swarm[1].id], [swarm[2].id]])
    text = prompts.agent3_verdicts_user_prompt(context, probe, {"option_ids": ["card_1"]}, swarm)
    assert "СТРУКТУРНЫЕ АНОМАЛИИ" in text
    assert "РАМКА РЕАЛЬНОСТИ" in text
    assert "1–2" in text and "40–60%" in text
    assert "Штрафы только внутри этого зонда" not in text or "не" in text.split("Штрафы только внутри этого зонда")[1][:6]
    assert "ширина" in text.lower() or "широкий" in text.lower()


def test_agent3_probe_prompt_carries_anomalies_and_admissions():
    context = _context()
    swarm = _swarm(8, priority=9)
    text = prompts.agent3_probe_user_prompt(context, swarm, [], 1, 1, 3)
    assert "СТРУКТУРНЫЕ АНОМАЛИИ" in text
    assert "доход" in text.lower()
    assert "УЖЕ НАЗВАНО ВСЛУХ" in text
    assert "АНТИ-ФАСАД" in text
    assert "ЗАПРЕЩЕНЫ зонды здравого смысла" in text


# ───────────────────────── 4. Сквозной mock-прогон ─────────────────────────


def _start(client):
    started = client.post("/api/session/start", json={"query": FACADE_QUERY}).json()
    calibrated = client.post(
        f"/api/session/{started['session_id']}/calibrate",
        json={"selected_chips": {}, "optional_answers": {}, "skipped": True},
    )
    assert calibrated.status_code == 200, calibrated.text
    return started["session_id"], calibrated.json()


def test_first_probe_checks_anomaly_not_commonsense(client):
    session_id, _ = _start(client)
    payload = client.post(f"/api/session/{session_id}/swarm/init", json={"hypotheses_count": 16}).json()
    probe = payload["probe"]
    root_ids = {h["id"] for h in payload["hypotheses_swarm"] if h["slice"] == "root_anomaly_and_reframing"}
    assert set(probe["target_hypothesis_ids"]) & root_ids
    labels = " ".join(option["label"].lower() for option in probe["options"])
    assert "доход" in labels or "база" in labels or "рывок" in labels
    assert "подушк" not in labels and "нельзя" not in labels
    # признания пользователя не превращаются в карточки
    assert "откладываю" not in labels


def test_mock_funnel_really_eliminates_and_confirms(client):
    session_id, _ = _start(client)
    payload = client.post(f"/api/session/{session_id}/swarm/init", json={"hypotheses_count": 16}).json()
    swarm = payload["hypotheses_swarm"]
    probe = payload["probe"]
    updates_per_step: list[int] = []
    while True:
        response = client.post(
            f"/api/session/{session_id}/probe",
            json={"option_ids": [probe["options"][0]["id"]]},
        )
        assert response.status_code == 200, response.text
        data = response.json()
        swarm = data["hypotheses_swarm"]
        updates_per_step.append(len(data["applied"]["weight_updates"]))
        if data["diagnosis_summary"]:
            break
        probe = data["next_probe"]

    assert updates_per_step[0] >= 4, "первый ответ обязан двигать широкий кусок роя"
    eliminated = [h for h in swarm if h["status"] == "eliminated"]
    confirmed = [h for h in swarm if h["status"] == "confirmed"]
    assert eliminated, "воронка обязана реально вычеркивать гипотезы"
    assert len(eliminated) >= 0.3 * len(swarm), "минимум 30% роя должно быть отсечено"
    assert confirmed, "хотя бы один фактор должен выйти в confirmed"
    assert all(0 < h["weight"] < weight_engine.ELIMINATION_THRESHOLD for h in eliminated)
