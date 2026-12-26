"""Фикс-итерация 1: пропуски — не ноль, карточки связаны с гипотезами, математика Радара жёстче."""

from __future__ import annotations

import json

import pytest

from backend.app import store
from backend.app.schemas import (
    Agent3ProbeOutput,
    Probe,
    ProbeAnswer,
    ProbeOption,
    SwarmHypothesisDraft,
)
from backend.app.services import info_gain_selector, prompts, weight_engine
from backend.tests.conftest import CAREER_QUERY

SLICES = ("root_reframing", "strategy_and_mechanics", "cognitive_trap", "hidden_payoff")


def _prepare(client, *, skip_group: str | None = None, skip_all: bool = False) -> dict:
    started = client.post("/api/session/start", json={"query": CAREER_QUERY}).json()
    groups = started["calibration_schema"]["chip_groups"]
    chips = {g["id"]: [g["options"][0]["id"]] for g in groups}
    if skip_all:
        chips = {}
    elif skip_group:
        chips.pop(skip_group, None)
    response = client.post(
        f"/api/session/{started['session_id']}/calibrate",
        json={"selected_chips": chips, "optional_answers": {}, "skipped": skip_all},
    )
    assert response.status_code == 200, response.text
    return response.json()


def _swarm(client, session_id: str, count: int = 8) -> dict:
    response = client.post(f"/api/session/{session_id}/swarm/init", json={"hypotheses_count": count})
    assert response.status_code == 200, response.text
    return response.json()


def _answer(client, session_id: str, option_ids: list[str], free_text: str = "", nothing_fits: bool = False) -> dict:
    response = client.post(
        f"/api/session/{session_id}/probe",
        json={"option_ids": option_ids, "free_text": free_text, "nothing_fits": nothing_fits},
    )
    assert response.status_code == 200, response.text
    return response.json()


# ───────────────────────── 1. пропуски = неизвестность, а не ноль ─────────────────────────


def test_skipped_chip_is_serialized_explicitly(client):
    payload = _prepare(client, skip_group="deadline")["final_context_payload"]
    fields = {item["field"]: item for item in payload["not_provided"]}
    assert "deadline" in fields
    skipped = fields["deadline"]
    assert skipped["status"] == "NOT_PROVIDED_BY_USER"
    assert skipped["kind"] == "calibration_chip"
    assert "НЕ считать" in skipped["meaning"]

    constraint = next(c for c in payload["confirmed_constraints"] if c["parameter_id"] == "deadline")
    assert constraint["answered"] is False
    assert constraint["status"] == "not_provided"
    assert "NOT_PROVIDED_BY_USER" in constraint["note"]

    handoff = " ".join(payload["handoff_notes"])
    assert "NOT_PROVIDED_BY_USER" in handoff
    assert "не ноль" in handoff
    assert "Неизвестно (NOT_PROVIDED_BY_USER" in payload["situation_framing"]

    # отвеченные группы в пропуски не попадают
    answered = {c["parameter_id"] for c in payload["confirmed_constraints"] if c["answered"]}
    assert not (answered & set(fields))


def test_calibration_has_no_open_questions_anymore(client):
    session = _prepare(client)
    assert session["calibration_schema"]["optional_questions"] == []
    payload = session["final_context_payload"]
    kinds = {item["field"]: item for item in payload["not_provided"]}
    assert not [f for f in kinds if f.startswith("q_")], "q_* больше не существуют: вопросы ушли в парадоксы"
    assert payload["open_answers"] == []


def test_fully_skipped_calibration_lists_everything(client):
    session = _prepare(client, skip_all=True)
    payload = session["final_context_payload"]
    groups = {g["id"] for g in session["calibration_schema"]["chip_groups"]}
    questions = {q["id"] for q in session["calibration_schema"]["optional_questions"]}
    listed = {item["field"] for item in payload["not_provided"]}
    assert groups <= listed
    assert questions <= listed
    assert all(item["status"] == "NOT_PROVIDED_BY_USER" for item in payload["not_provided"])
    assert "NOT_PROVIDED_BY_USER" in " ".join(payload["handoff_notes"])


def test_agent_prompts_carry_not_provided_block(client):
    session = _prepare(client, skip_group="deadline")
    payload = session["final_context_payload"]
    context = store.load_session(session["session_id"]).final_context_payload
    assert context is not None
    profile = store.load_profile()

    swarm_prompt = prompts.agent2_user_prompt(context, profile, 8, 2)
    swarm = weight_engine.build_swarm(
        [
            SwarmHypothesisDraft(
                slice=SLICES[i % 4],
                title=f"Версия {i}",
                description="Проверяемая гипотеза для проверки состава промпта.",
                initial_priority=5,
            )
            for i in range(8)
        ],
        8,
    )
    probe_prompt = prompts.agent3_probe_user_prompt(context, swarm, [], 1, 1, 3)
    verdicts_prompt = prompts.agent3_verdicts_user_prompt(
        context,
        Probe(
            step=1,
            probe_type="provocation_cards",
            question="Что из этого ближе к правде?",
            why_this_split="делим массу",
            options=[
                ProbeOption(id="card_1", label="Первый механизм", target_hypothesis_ids=["H01"]),
                ProbeOption(id="card_2", label="Второй механизм", target_hypothesis_ids=["H02"]),
                ProbeOption(id="card_3", label="Третий механизм", target_hypothesis_ids=["H03"]),
            ],
            target_hypothesis_ids=["H01", "H02", "H03"],
        ),
        {"option_ids": ["card_1"], "chosen_labels": ["Первый механизм"], "free_text": "", "nothing_fits": False},
        swarm,
    )
    assert "NOT_PROVIDED_BY_USER" in swarm_prompt
    assert "deadline" in swarm_prompt
    assert "неизвестность" in swarm_prompt.lower()

    for prompt in (swarm_prompt, probe_prompt, verdicts_prompt):
        assert "ПРОПУЩЕННЫЕ ПАРАМЕТРЫ" in prompt
    assert "НЕВЫБРАННЫЕ ВАРИАНТЫ" in verdicts_prompt

    agent2_system = prompts.agent2_system_prompt()
    agent3_system = prompts.agent3_system_prompt()
    for system in (agent2_system, agent3_system):
        assert "NOT_PROVIDED_BY_USER" in system
        assert "ноль" in system.lower()
    assert "только потому, что" in agent3_system  # запрещённая конструкция явно названа
    assert "атомарный" in agent3_system
    assert "linked_hypothesis_ids" in agent3_system
    assert payload["not_provided"]


def test_mock_swarm_does_not_assert_missing_runway(client):
    session = _prepare(client, skip_group="track_record")
    payload = _swarm(client, session["session_id"], 8)
    descriptions = " ".join(h["description"] for h in payload["hypotheses_swarm"]).lower()
    # пропуск не превращается в утверждение «подушки нет» ни в одном срезе
    for claim in ("подушки нет", "денег нет", "денег ноль", "нет подушки"):
        assert claim not in descriptions, claim
    # а сам пропуск остаётся явной неизвестностью в контексте
    not_provided = {item["field"] for item in session["final_context_payload"]["not_provided"]}
    assert "track_record" in not_provided


# ───────────────────────── 2. карточки ↔ гипотезы и вердикты ─────────────────────────


def test_cards_carry_linked_hypothesis_ids(client):
    session = _prepare(client)
    payload = _swarm(client, session["session_id"], 8)
    probe = payload["probe"]
    assert probe["probe_type"] == "provocation_cards"
    assert len(probe["options"]) >= 3
    known = {h["id"] for h in payload["hypotheses_swarm"]}
    offered: list[str] = []
    for option in probe["options"]:
        assert option["linked_hypothesis_ids"], "карточка обязана знать, кого она представляет"
        assert set(option["linked_hypothesis_ids"]) <= known
        offered.extend(option["linked_hypothesis_ids"])
    assert set(probe["target_hypothesis_ids"]) <= set(offered)


def test_selected_card_raised_and_others_refuted(client):
    session = _prepare(client)
    payload = _swarm(client, session["session_id"], 8)
    probe = payload["probe"]
    chosen = probe["options"][0]
    linked = set(chosen["linked_hypothesis_ids"])
    others = {hid for option in probe["options"][1:] for hid in option["linked_hypothesis_ids"]} - linked

    data = _answer(client, session["session_id"], [chosen["id"]])
    verdicts = {u["hypothesis_id"]: u["verdict"] for u in data["applied"]["weight_updates"]}
    for hid in linked:
        assert verdicts[hid] in {"support_soft", "support_hard"}
    for hid in others:
        assert verdicts[hid] in {"refute_soft", "refute_hard"}, "невыбранная карточка не может оставить neutral"

    swarm = {h["id"]: h for h in data["hypotheses_swarm"]}
    assert all(swarm[hid]["weight"] > 0 for hid in linked if swarm[hid]["status"] != "eliminated")
    # уверенности независимы: отказ от карточки роняет её фактор, но не обнуляет и не нормирует роя
    for hid in others:
        before = next(u for u in data["applied"]["weight_updates"] if u["hypothesis_id"] == hid)
        assert before["weight_after"] < before["weight_before"]


def test_fork_partial_with_text_does_not_boost_target(client):
    session = _prepare(client)
    payload = _swarm(client, session["session_id"], 16)
    first = payload["probe"]
    data = _answer(client, session["session_id"], [first["options"][0]["id"]])
    fork = data["next_probe"]
    assert fork["probe_type"] == "direct_fork"
    targets = set(fork["target_hypothesis_ids"])
    other = next(h for h in data["hypotheses_swarm"] if h["id"] not in targets and h["status"] == "active")

    answer = _answer(client, session["session_id"], ["partial"], free_text=other["title"])
    verdicts = {u["hypothesis_id"]: u["verdict"] for u in answer["applied"]["weight_updates"]}
    for hid in targets:
        assert verdicts.get(hid, "neutral") in {"neutral", "refute_soft", "refute_hard"}, (
            "«частично» с текстом не бустит цель"
        )
    assert any(v in {"support_soft", "support_hard"} for hid, v in verdicts.items() if hid not in targets), (
        "текст должен поддержать тот механизм, который подтверждает"
    )


def test_fork_partial_without_text_does_not_overboost_target(client):
    session = _prepare(client)
    payload = _swarm(client, session["session_id"], 16)
    probe = payload["probe"]
    data = _answer(client, session["session_id"], [probe["options"][0]["id"]])
    fork = data["next_probe"]
    assert fork["probe_type"] == "direct_fork"
    targets = set(fork["target_hypothesis_ids"])
    before = {h["id"]: h["weight"] for h in data["hypotheses_swarm"]}
    answer = _answer(client, session["session_id"], ["partial"])
    for update in answer["applied"]["weight_updates"]:
        if update["hypothesis_id"] not in targets:
            continue
        assert update["verdict"] != "support_hard", "«частично» не может дать жёсткий буст"
        assert update["multiplier"] <= weight_engine.VERDICT_MULTIPLIERS["support_soft"]
        if before[update["hypothesis_id"]] > 0:
            assert update["weight_after"] <= before[update["hypothesis_id"]] * 2.5 + 1e-6


def test_nothing_fits_asks_for_clarification_instead_of_zeroing_swarm(client):
    session = _prepare(client)
    payload = _swarm(client, session["session_id"], 16)
    before = {h["id"]: h["weight"] for h in payload["hypotheses_swarm"]}

    data = _answer(client, session["session_id"], [], nothing_fits=True)

    assert data["diagnosis_summary"] is None, "«всё мимо» без текста не имеет права закрывать воронку"
    assert data["applied"]["model_miss"] is True
    assert data["applied"]["recovery"] == "clarify"
    assert data["applied"]["weight_updates"] == [], "промах карточек не двигает веса как сопротивление"
    assert data["next_probe"]["probe_type"] == "clarify_miss"
    assert {h["id"]: h["weight"] for h in data["hypotheses_swarm"]} == before
    stored = client.get(f"/api/session/{session['session_id']}").json()
    assert any(event["step"] == "model_miss" for event in stored["events"])

    clarified = _answer(
        client,
        session["session_id"],
        [],
        free_text="Обрывается не в карточках: я не могу назвать жене, что денег больше нет",
    )
    assert clarified["diagnosis_summary"] is None
    assert clarified["applied"]["recovery"] == "clarify"
    added = set(clarified["applied"]["mutated_ids"])
    assert 2 <= len(added) <= 4, "после пояснения рой обязан получить 2–4 свежие гипотезы"
    assert clarified["next_probe"] is not None
    assert clarified["next_probe"]["probe_type"] != "clarify_miss"


def test_guard_fixes_sloppy_model_verdicts():
    options = [
        ProbeOption(id="card_1", label="Карточка один", target_hypothesis_ids=["H01"], linked_hypothesis_ids=["H01"]),
        ProbeOption(id="card_2", label="Карточка два", target_hypothesis_ids=["H02"], linked_hypothesis_ids=["H02"]),
        ProbeOption(id="card_3", label="Карточка три", target_hypothesis_ids=["H03"], linked_hypothesis_ids=["H03"]),
    ]
    probe = Probe(
        step=1,
        probe_type="provocation_cards",
        question="Что из этого ближе к правде?",
        why_this_split="делим массу",
        options=options,
        target_hypothesis_ids=["H01", "H02", "H03"],
    )
    swarm = weight_engine.build_swarm(
        [
            SwarmHypothesisDraft(
                slice=SLICES[i % 4],
                title=f"Версия {i}",
                description="Проверяемая гипотеза для теста guard-логики.",
                initial_priority=5,
            )
            for i in range(4)
        ],
        4,
    )
    # модель поленилась: всё neutral
    fixed, notes = info_gain_selector.apply_answer_guards(probe, ProbeAnswer(option_ids=["card_1"]), swarm, {})
    assert fixed["H01"] == "support_soft"
    assert fixed["H02"] == "refute_soft" and fixed["H03"] == "refute_soft"
    # широкий круг: четвёртая живая версия тоже задевается, иначе нет отсечения
    assert fixed["H04"] == "refute_soft"
    assert len(notes) == 4

    # текст пользователя сильнее выбранной карточки: не перебиваем refute модели
    fixed_text, _ = info_gain_selector.apply_answer_guards(
        probe,
        ProbeAnswer(option_ids=["card_1"], free_text="Нет, вообще не про это"),
        swarm,
        {"H01": "refute_soft"},
    )
    assert fixed_text["H01"] == "refute_soft"

    # fork: «частично» + текст снимает буст модели
    fork = Probe(
        step=2,
        probe_type="direct_fork",
        question="Главное — страх провала?",
        why_this_split="проверяем лидера",
        options=[
            ProbeOption(id="hit", label="Попал в точку", target_hypothesis_ids=["H01"], linked_hypothesis_ids=["H01"]),
            ProbeOption(id="partial", label="Частично", target_hypothesis_ids=["H01"], linked_hypothesis_ids=["H01"]),
            ProbeOption(id="miss", label="Вообще мимо", target_hypothesis_ids=["H01"], linked_hypothesis_ids=["H01"]),
        ],
        target_hypothesis_ids=["H01"],
    )
    fixed_fork, _ = info_gain_selector.apply_answer_guards(
        fork,
        ProbeAnswer(option_ids=["partial"], free_text="Дело в другом: дело в деньгах"),
        swarm,
        {"H01": "support_hard"},
    )
    assert fixed_fork["H01"] == "neutral"


# ───────────────────────── 3. математика весов и отсечение ─────────────────────────


def test_multipliers_match_fix_spec():
    assert weight_engine.VERDICT_MULTIPLIERS == {
        "refute_hard": 0.04,
        "refute_soft": 0.22,
        "neutral": 1.0,
        "support_soft": 2.8,
        "support_hard": 6.0,
    }
    assert info_gain_selector.VERDICT_WEIGHT == weight_engine.VERDICT_MULTIPLIERS
    # отсечение больше не зависит от размера роя: порог абсолютный
    assert weight_engine.ELIMINATION_THRESHOLD == pytest.approx(0.20)
    assert weight_engine.CONFIRMED_THRESHOLD == pytest.approx(0.72)


def test_eliminated_keep_confidence_and_can_be_resurrected():
    """Отсечение не обнуляет фактор: уверенность хранится, поэтому правда может вернуться."""
    drafts = [
        SwarmHypothesisDraft(
            slice=SLICES[i % 4],
            title=f"Версия {i}",
            description="Проверяемая гипотеза для теста независимых уверенностей.",
            initial_priority=7,
        )
        for i in range(8)
    ]
    swarm = weight_engine.build_swarm(drafts, 8)
    verdicts = {h.id: "refute_hard" for h in swarm[1:]}
    verdicts[swarm[0].id] = "support_hard"
    swarm, updates = weight_engine.apply_verdicts(swarm, verdicts, 8)

    eliminated = [h for h in swarm if h.status == "eliminated"]
    assert len(eliminated) == 7
    assert all(0 < h.weight < weight_engine.ELIMINATION_THRESHOLD for h in eliminated)
    assert swarm[0].status == "confirmed" and swarm[0].weight >= weight_engine.CONFIRMED_THRESHOLD
    assert any(update.eliminated for update in updates)

    # новый факт реабилитирует вычеркнутую гипотезу: support поднимает её обратно
    zombie = eliminated[0]
    swarm, updates = weight_engine.apply_verdicts(swarm, {zombie.id: "support_hard"}, 8)
    restored = next(h for h in swarm if h.id == zombie.id)
    assert restored.status in {"active", "confirmed"} and restored.weight > weight_engine.ELIMINATION_THRESHOLD


def test_funnel_collapses_and_eliminates_losers(client):
    session = _prepare(client)
    payload = _swarm(client, session["session_id"], 8)
    session_id = session["session_id"]

    probes = 0
    eliminated: set[str] = set()
    while True:
        probe = payload["probe"]
        data = _answer(client, session_id, [probe["options"][0]["id"]])
        probes += 1
        eliminated |= {h["id"] for h in data["hypotheses_swarm"] if h["status"] == "eliminated"}
        if data["diagnosis_summary"]:
            summary = data["diagnosis_summary"]
            break
        payload = {"probe": data["next_probe"], "hypotheses_swarm": data["hypotheses_swarm"]}

    assert probes <= 3
    confirmed = [h for h in data["hypotheses_swarm"] if h["status"] == "confirmed"]
    assert confirmed, "воронка обязана вывести хотя бы один подтверждённый фактор"
    assert summary["active_left"] == len([h for h in data["hypotheses_swarm"] if h["status"] == "active"])
    top = max(h["weight"] for h in data["hypotheses_swarm"] if h["status"] != "eliminated")
    assert top >= weight_engine.CONFIRMED_THRESHOLD, "верх роя должен быть подтверждён, а не размазан"


def test_probe_output_schema_accepts_linked_ids():
    output = Agent3ProbeOutput.model_validate(
        {
            "probe_type": "provocation_cards",
            "question": "Что из этого ближе к правде?",
            "why_this_split": "делим массу",
            "target_hypothesis_ids": ["H01", "H02"],
            "options": [
                {
                    "id": "card_1",
                    "label": "Первый механизм",
                    "target_hypothesis_ids": ["H01"],
                    "linked_hypothesis_ids": ["H01"],
                },
                {
                    "id": "card_2",
                    "label": "Второй механизм",
                    "target_hypothesis_ids": ["H02"],
                    "linked_hypothesis_ids": ["H02"],
                },
                {
                    "id": "card_3",
                    "label": "Третий механизм",
                    "target_hypothesis_ids": ["H01", "H02"],
                    "linked_hypothesis_ids": ["H01", "H02"],
                },
            ],
        }
    )
    assert output.options[0].linked_hypothesis_ids == ["H01"]


def test_session_events_log_verdict_guard(client, monkeypatch):
    from backend.app.services import mock_llm

    original = mock_llm.generate

    def sloppy(system_prompt: str, user_prompt: str) -> str:
        """Имитируем ленивую модель: на карточки отвечает neutral, guard обязан дочинить."""
        data = json.loads(original(system_prompt, user_prompt))
        if "## РЕЖИМ\n\nverdicts" in user_prompt:
            for entry in data.get("verdicts", []):
                entry["verdict"] = "neutral"
        return json.dumps(data, ensure_ascii=False)

    monkeypatch.setattr(mock_llm, "generate", sloppy)

    session = _prepare(client)
    payload = _swarm(client, session["session_id"], 8)
    data = _answer(client, session["session_id"], [payload["probe"]["options"][0]["id"]])
    verdicts = {u["hypothesis_id"]: u["verdict"] for u in data["applied"]["weight_updates"]}
    assert "support_soft" in verdicts.values()
    assert "refute_soft" in verdicts.values()

    stored = client.get(f"/api/session/{session['session_id']}").json()
    guard_events = [event for event in stored["events"] if event["step"] == "verdict_guard"]
    assert guard_events, "правки правил карточек должны попадать в журнал сессии"
    assert "refute_soft" in guard_events[0]["note"]
