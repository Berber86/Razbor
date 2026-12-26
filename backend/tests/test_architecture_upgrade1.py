"""Архитектурный апгрейд 1/3: независимые вероятности, мутация роя и факт-ориентированные зонды.

Проверяем ядро Шага 2: радар больше не нормируется к 1.0 (факторы из разных срезов не пожирают
друг друга), уверенность считается log-odds на бэкенде, статусы выводятся из порогов,
рой мутирует на новый эмпирический факт, а вычеркнутая гипотеза может быть реабилитирована.
"""

from __future__ import annotations

import pytest

from backend.app.schemas import (
    Agent3VerdictsOutput,
    MutatedHypothesisDraft,
    Probe,
    ProbeAnswer,
    ProbeOption,
    SwarmHypothesisDraft,
)
from backend.app.services import info_gain_selector, prompts, weight_engine
from backend.tests.conftest import CAREER_QUERY

SLICES = (
    "root_anomaly_and_reframing",
    "strategy_and_mechanics",
    "attribution_and_illusions",
    "hidden_context_and_payoff",
)


def _prepare(client, query: str = CAREER_QUERY) -> dict:
    started = client.post("/api/session/start", json={"query": query})
    assert started.status_code == 200, started.text
    payload = started.json()
    calibrated = client.post(
        f"/api/session/{payload['session_id']}/calibrate",
        json={"selected_chips": {}, "optional_answers": {}, "skipped": True},
    )
    assert calibrated.status_code == 200, calibrated.text
    return calibrated.json()


def _init_swarm(client, session_id: str, count: int = 16) -> dict:
    response = client.post(f"/api/session/{session_id}/swarm/init", json={"hypotheses_count": count})
    assert response.status_code == 200, response.text
    return response.json()


def _answer(client, session_id: str, payload: dict) -> dict:
    response = client.post(f"/api/session/{session_id}/probe", json=payload)
    assert response.status_code == 200, response.text
    return response.json()


def _swarm(count: int = 8) -> list:
    per_slice = count // 4
    drafts = [
        SwarmHypothesisDraft(
            slice=slice_name,
            title=f"{slice_name} версия {index}",
            description="Проверяемая гипотеза для теста независимого радара.",
            initial_priority=6 + (index % 4),
        )
        for slice_name in SLICES
        for index in range(per_slice)
    ]
    return weight_engine.build_swarm(drafts, count)


# ───────────────────────── 1. Независимые вероятности ─────────────────────────


def test_initial_confidence_maps_priority_without_normalization():
    # старт заведомо ниже порога confirmed: гипотеза обязана заслужить подтверждение
    assert weight_engine.initial_confidence(1) == pytest.approx(0.255)
    assert weight_engine.initial_confidence(5) == pytest.approx(0.395)
    assert weight_engine.initial_confidence(10) == pytest.approx(0.57)
    assert weight_engine.initial_confidence(0) == pytest.approx(0.255)  # обрезка снизу
    assert weight_engine.initial_confidence(99) == pytest.approx(0.57)  # обрезка сверху

    swarm = _swarm(16)
    assert all(0.255 <= h.weight <= 0.57 for h in swarm)
    assert all(h.status == "active" for h in swarm)
    # сумма больше 1.0 — это нормально: уверенности независимы
    assert sum(h.weight for h in swarm) > 1.0


def test_log_odds_update_matches_formula_and_clamps():
    # 0.5 → odds 1.0 → ×6.0 = 6.0 → 6.0/7.0
    assert weight_engine.update_confidence(0.5, 6.0) == pytest.approx(6.0 / 7.0, abs=1e-6)
    assert weight_engine.update_confidence(0.5, 0.04) == pytest.approx(0.04 / 1.04, abs=1e-6)
    assert weight_engine.update_confidence(0.5, 1.0) == pytest.approx(0.5)
    # clamp: уверенность не залипает в 0 и 1
    assert weight_engine.update_confidence(0.99, 6.0) <= 0.99
    assert weight_engine.update_confidence(0.01, 0.04) >= 0.01
    for verdict, multiplier in weight_engine.VERDICT_MULTIPLIERS.items():
        assert multiplier == {
            "refute_hard": 0.04,
            "refute_soft": 0.22,
            "neutral": 1.0,
            "support_soft": 2.8,
            "support_hard": 6.0,
        }[verdict]


def test_status_thresholds_are_absolute():
    assert weight_engine.status_for_confidence(0.199) == "eliminated"
    assert weight_engine.status_for_confidence(0.20) == "active"
    assert weight_engine.status_for_confidence(0.719) == "active"
    assert weight_engine.status_for_confidence(0.72) == "confirmed"
    assert weight_engine.ELIMINATION_THRESHOLD == 0.20
    assert weight_engine.CONFIRMED_THRESHOLD == 0.72


def test_strong_hypothesis_after_soft_refute_is_eliminated_not_stuck_at_18_percent():
    """Старт 0.50 × 0.22 даёт 0.1803: при пороге 0.18 версия застревала, при 0.20 — вычеркнута."""
    swarm = _swarm(8)
    target = swarm[0]
    target.weight = target.previous_weight = 0.50
    target.status = "active"

    swarm, updates = weight_engine.apply_verdicts(swarm, {target.id: "refute_soft"}, 8)

    assert target.weight == pytest.approx(0.1803, abs=0.0001)
    assert target.status == "eliminated"
    assert next(u for u in updates if u.hypothesis_id == target.id).eliminated is True


def test_slices_do_not_eat_each_other():
    """Гипотеза из «Стратегии» не обнуляет объективные факты из «Реальности»."""
    swarm = _swarm(8)
    reality = next(h for h in swarm if h.slice == "root_anomaly_and_reframing")
    strategy = next(h for h in swarm if h.slice == "strategy_and_mechanics")

    swarm, _ = weight_engine.apply_verdicts(swarm, {reality.id: "support_hard"}, 8)
    swarm, _ = weight_engine.apply_verdicts(swarm, {strategy.id: "support_hard"}, 8)

    reality_now = next(h for h in swarm if h.id == reality.id)
    strategy_now = next(h for h in swarm if h.id == strategy.id)
    assert reality_now.status == "confirmed" and strategy_now.status == "confirmed"
    assert reality_now.weight > weight_engine.CONFIRMED_THRESHOLD
    assert strategy_now.weight > weight_engine.CONFIRMED_THRESHOLD
    # раньше сумма активных весов была 1.0, и второй факт обесценивал первый
    assert reality_now.weight + strategy_now.weight > 1.0


def test_unrelated_hypotheses_gets_neutral_and_keep_confidence():
    swarm = _swarm(8)
    before = {h.id: h.weight for h in swarm}
    verdicts = {swarm[0].id: "support_hard"}
    swarm, updates = weight_engine.apply_verdicts(swarm, verdicts, 8)

    for hypothesis in swarm[1:]:
        assert hypothesis.weight == pytest.approx(before[hypothesis.id])
        assert hypothesis.status == "active"
    # в лог попала только затронутая гипотеза
    assert [u.hypothesis_id for u in updates] == [swarm[0].id]


def test_card_guards_refute_cards_and_nearby_competitors():
    swarm = _swarm(8)
    options = [
        ProbeOption(id="card_1", label="Первый механизм", target_hypothesis_ids=[swarm[0].id],
                    linked_hypothesis_ids=[swarm[0].id]),
        ProbeOption(id="card_2", label="Второй механизм", target_hypothesis_ids=[swarm[1].id],
                    linked_hypothesis_ids=[swarm[1].id]),
        ProbeOption(id="card_3", label="Третий механизм", target_hypothesis_ids=[swarm[2].id],
                    linked_hypothesis_ids=[swarm[2].id]),
    ]
    probe = Probe(
        step=1,
        probe_type="provocation_cards",
        question="Что из этого ближе к правде?",
        why_this_split="два механизма против одного",
        options=options,
        target_hypothesis_ids=[swarm[0].id, swarm[1].id, swarm[2].id],
    )
    verdicts, _ = info_gain_selector.apply_answer_guards(
        probe, ProbeAnswer(option_ids=["card_1"]), swarm, {}
    )
    assert verdicts[swarm[0].id] == "support_soft"
    assert verdicts[swarm[1].id] == "refute_soft"
    assert verdicts[swarm[2].id] == "refute_soft"
    # широкое обновление: конкурент в срезе проверенного механизма тоже ослабляется
    assert verdicts[swarm[3].id] == "refute_soft"
    assert len([v for v in verdicts.values() if v != "neutral"]) >= 5
    # широкий круг: задеваются и смежные срезы, но не весь рой
    touched = [hypothesis for hypothesis in swarm if hypothesis.id in verdicts]
    assert len(touched) >= 5
    assert len(touched) < len(swarm)


# ───────────────────────── 2. Условие остановки ─────────────────────────


def test_funnel_stops_when_radar_converges():
    swarm = _swarm(16)
    for hypothesis in swarm:
        hypothesis.weight = 0.1
        hypothesis.status = "eliminated"
    swarm[0].weight, swarm[0].status = 0.9, "confirmed"
    swarm[1].weight, swarm[1].status = 0.5, "active"
    swarm[2].weight, swarm[2].status = 0.3, "active"

    stop, status, reason = weight_engine.stop_decision(16, 2, swarm)
    assert stop is True and status == "completed_early" and "отсечено" in reason

    # третий факт в зоне неопределённости — радар ещё не сошёлся
    swarm[3].weight, swarm[3].status = 0.45, "active"
    assert weight_engine.stop_decision(16, 2, swarm)[0] is False

    stop, status, _ = weight_engine.stop_decision(16, 4, swarm)
    assert stop is True and status == "max_probes_reached"


def test_funnel_does_not_stop_while_nothing_is_eliminated():
    swarm = _swarm(8)
    for hypothesis in swarm:
        hypothesis.weight, hypothesis.status = 0.1, "eliminated"
    swarm[0].weight, swarm[0].status = 0.6, "active"
    swarm[1].weight, swarm[1].status = 0.5, "active"
    # серая зона узкая, отсечено 75% роя — воронка сработала уже после первого зонда
    stop, status, reason = weight_engine.stop_decision(8, 1, swarm)
    assert stop is True and status == "completed_early" and "отсечено" in reason

    # а вот если ничего не отсечено, узкая серая зона — ещё не повод останавливаться
    fresh = _swarm(32)
    fresh[0].weight, fresh[0].status = 0.6, "active"
    fresh[1].weight, fresh[1].status = 0.5, "active"
    assert weight_engine.stop_decision(32, 2, fresh)[0] is False
    assert weight_engine.stop_decision(32, 4, fresh)[1] == "max_probes_reached"


# ───────────────────────── 3. Мутация роя ─────────────────────────


def _mutants() -> list[MutatedHypothesisDraft]:
    return [
        MutatedHypothesisDraft(
            slice="strategy_and_mechanics",
            title="Продукт решает бесплатную боль, но не конвертируется в деньги",
            description="Показы были, платящих нет: узкое место в платном оффере, а не в идее.",
        ),
        MutatedHypothesisDraft(
            slice="strategy_and_mechanics",
            title="Проверка рынка упёрлась в продажи, а не в продукт",
            description="Путь от интереса до оплаты не построен, поэтому конверсия равна нулю.",
        ),
    ]


def test_mutation_requires_substantial_new_fact():
    assert info_gain_selector.mutation_allowed(ProbeAnswer(free_text="не знаю")) is False
    assert info_gain_selector.mutation_allowed(ProbeAnswer(free_text="показал людям")) is False
    assert info_gain_selector.mutation_allowed(ProbeAnswer(free_text="Показал 30 людям, 3 юзера, 0 платящих")) is True
    assert info_gain_selector.mutation_allowed(ProbeAnswer(free_text="Взял ещё один кредит на 400 тысяч")) is True


def test_mutation_adds_new_hypotheses_with_start_confidence():
    swarm = _swarm(8)
    answer = ProbeAnswer(free_text="Показал 30 людям, 3 юзера, 0 платящих")
    swarm, notes = info_gain_selector.apply_mutations(swarm, _mutants(), answer)

    assert len(swarm) == 10
    mutated = [h for h in swarm if h.is_mutated]
    assert len(mutated) == 2
    assert [h.id for h in mutated] == ["H09", "H10"]
    assert all(0.65 <= h.weight <= 0.75 for h in mutated)
    assert all(h.status == "active" for h in mutated), "новая версия не подтверждена до зонда"
    assert all(h.slice == "strategy_and_mechanics" for h in mutated)
    assert notes and "мутация" in notes[0]

    # без нового факта мутация не применяется
    fresh = _swarm(8)
    fresh, silent = info_gain_selector.apply_mutations(fresh, _mutants(), ProbeAnswer(free_text="ну не знаю"))
    assert len(fresh) == 8 and silent == []


def test_mutation_drops_duplicates_and_respects_session_limit():
    swarm = _swarm(8)
    answer = ProbeAnswer(free_text="Показал 30 людям, 3 юзера, 0 платящих")
    duplicate = MutatedHypothesisDraft(
        slice="root_anomaly_and_reframing",
        title=swarm[0].title,
        description="Пересказ уже существующей гипотезы под видом новой.",
    )
    swarm, notes = info_gain_selector.apply_mutations(swarm, [duplicate], answer)
    assert len(swarm) == 8
    assert any("дублирует" in note for note in notes)

    distinct = (
        "Скрытая выгода паузы",
        "Вторичный выигрыш откладывания",
        "Конфликт перенесён из семьи",
        "Проблема защищает от разговора",
        "Боль даёт статус мученика",
        "Смысл держать статус не решено",
        "Вина как рычаг контроля",
    )
    for title in distinct:
        draft = MutatedHypothesisDraft(
            slice="hidden_context_and_payoff",
            title=title,
            description="Уникальная мутация: конфликт переносится в другую сферу.",
        )
        swarm, _ = info_gain_selector.apply_mutations(swarm, [draft], answer)
    assert sum(1 for h in swarm if h.is_mutated) == weight_engine.MUTATIONS_PER_SESSION


def test_resurrection_of_eliminated_hypothesis():
    swarm = _swarm(8)
    swarm, _ = weight_engine.apply_verdicts(swarm, {h.id: "refute_hard" for h in swarm[:3]}, 8)
    dead = [h for h in swarm if h.status == "eliminated"]
    assert len(dead) == 3
    assert all(0 < h.weight < weight_engine.ELIMINATION_THRESHOLD for h in dead)

    swarm, updates = weight_engine.apply_verdicts(swarm, {dead[0].id: "support_hard"}, 8)
    restored = next(h for h in swarm if h.id == dead[0].id)
    assert restored.status in {"active", "confirmed"}
    assert restored.weight > weight_engine.ELIMINATION_THRESHOLD
    assert next(u for u in updates if u.hypothesis_id == restored.id).eliminated is False


def test_verdicts_schema_accepts_at_most_two_mutations():
    payload = {
        "read": "Пользователь вбросил новый факт про рынок",
        "verdicts": [],
        "mutated_hypotheses": [m.model_dump(mode="json") for m in _mutants()],
    }
    parsed = Agent3VerdictsOutput.model_validate(payload)
    assert len(parsed.mutated_hypotheses) == 2

    payload["mutated_hypotheses"] = [m.model_dump(mode="json") for m in _mutants()] * 2
    with pytest.raises(ValueError):
        Agent3VerdictsOutput.model_validate(payload)


# ───────────────────────── 4. Промпты Агента 2/3 ─────────────────────────


def test_agent3_prompt_states_independence_empirics_and_mutation():
    text = prompts.agent3_system_prompt()
    lowered = text.lower()
    assert "независим" in lowered
    assert "не нормируется" in lowered
    assert "эмпирика прежде метафор" in lowered
    assert "анти-трюизм" in lowered
    assert "mutated_hypotheses" in text
    assert "переоцени все живые гипотезы" in lowered


def test_swarm_prompt_declares_independent_confidence():
    text = prompts.agent2_system_prompt().lower()
    assert "независим" in text
    assert "не нормируется" in text
    assert "25.5…57%" in text


def test_verdicts_prompt_carries_eliminated_and_mutation_contract(client):
    session = _prepare(client)
    context = client.get(f"/api/session/{session['session_id']}").json()
    from backend.app import store

    final = store.load_session(session["session_id"]).final_context_payload
    assert final is not None
    swarm = _swarm(8)
    swarm, _ = weight_engine.apply_verdicts(swarm, {swarm[0].id: "refute_hard"}, 8)
    probe = Probe(
        step=2,
        probe_type="direct_fork",
        question="Это про тебя?",
        options=[
            ProbeOption(id="hit", label="Попал в точку", target_hypothesis_ids=[swarm[1].id]),
            ProbeOption(id="partial", label="Частично", target_hypothesis_ids=[swarm[1].id]),
            ProbeOption(id="miss", label="Вообще мимо", target_hypothesis_ids=[swarm[1].id]),
        ],
        target_hypothesis_ids=[swarm[1].id],
    )
    prompt = prompts.agent3_verdicts_user_prompt(
        final,
        probe,
        {"option_ids": ["partial"], "free_text": "Показал 30 людям, 0 платящих", "nothing_fits": False},
        swarm,
    )
    assert "ВЫЧЕРКНУТЫЕ ГИПОТЕЗЫ" in prompt
    assert swarm[0].id in prompt
    assert "mutated_hypotheses" in prompt
    assert "1–2" in prompt and "40–60%" in prompt and "Ширина важнее осторожности" in prompt
    assert context["session_id"] == session["session_id"]


def test_slice_strength_counts_confirmed_across_slices():
    swarm = _swarm(8)
    reality = next(h for h in swarm if h.slice == "root_anomaly_and_reframing")
    strategy = next(h for h in swarm if h.slice == "strategy_and_mechanics")
    swarm, _ = weight_engine.apply_verdicts(swarm, {reality.id: "support_hard"}, 8)
    swarm, _ = weight_engine.apply_verdicts(swarm, {strategy.id: "support_hard"}, 8)

    strength = prompts.slice_strength(swarm)
    assert strength["root_anomaly_and_reframing"]["confirmed"] == 1
    assert strength["strategy_and_mechanics"]["confirmed"] == 1
    assert strength["attribution_and_illusions"]["confirmed"] == 0


# ───────────────────────── 5. Сквозной прогон ─────────────────────────


def test_first_probe_targets_root_anomaly_not_just_topic(client):
    session = _prepare(client)
    payload = _init_swarm(client, session["session_id"], 8)
    probe = payload["probe"]
    assert probe["probe_type"] == "provocation_cards"
    root_ids = {h["id"] for h in payload["hypotheses_swarm"] if h["slice"] == "root_anomaly_and_reframing"}
    assert set(probe["target_hypothesis_ids"]) & root_ids, "первый зонд обязан бить в корень, а не в тему"
    labels = " ".join(option["label"].lower() for option in probe["options"])
    assert any(word in labels for word in ("база", "деньг", "рывок", "корен", "аномал"))
    # никакой житейской очевидности, с которой согласится кто угодно
    assert "нельзя" not in labels and "имеет смысл" not in labels
    # карточки привязаны к живым гипотезам, а не к абстракциям
    known = {h["id"] for h in payload["hypotheses_swarm"]}
    for option in probe["options"]:
        assert set(option["linked_hypothesis_ids"]) <= known


def test_new_fact_mutates_swarm_and_confirms_factors(client):
    session = _prepare(client)
    payload = _init_swarm(client, session["session_id"], 16)
    session_id = session["session_id"]

    first = _answer(client, session_id, {"option_ids": [payload["probe"]["options"][0]["id"]]})
    fork = first["next_probe"]
    assert fork is not None
    before_ids = {h["id"] for h in first["hypotheses_swarm"]}
    fork_choice = "partial" if fork["probe_type"] == "direct_fork" else fork["options"][0]["id"]

    data = _answer(
        client,
        session_id,
        {
            "option_ids": [fork_choice],
            "free_text": "На самом деле показал 30 людям, 3 активных юзера, 0 платящих",
            "nothing_fits": False,
        },
    )
    mutated = data["applied"]["mutated_ids"]
    assert mutated, "новый эмпирический факт обязан породить новые гипотезы"
    swarm = {h["id"]: h for h in data["hypotheses_swarm"]}
    for hid in mutated:
        assert hid not in before_ids
        assert swarm[hid]["is_mutated"] is True
        assert 0.65 <= swarm[hid]["weight"] <= 0.75
        assert swarm[hid]["status"] == "active"

    stored = client.get(f"/api/session/{session_id}").json()
    events = [event for event in stored["events"] if event["step"] == "swarm_mutated"]
    assert events, "мутация обязана попасть в журнал сессии"

    # на выходе может быть несколько подтверждённых факторов одновременно
    while data.get("next_probe") and not data.get("diagnosis_summary"):
        data = _answer(client, session_id, {"option_ids": [data["next_probe"]["options"][0]["id"]]})
    assert data["diagnosis_summary"] is not None
    confirmed = [h for h in data["hypotheses_swarm"] if h["status"] == "confirmed"]
    assert set(data["diagnosis_summary"]["winner_ids"]) == {h["id"] for h in confirmed}
    assert len(confirmed) >= 1
