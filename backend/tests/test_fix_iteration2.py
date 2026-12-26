"""Фикс-итерация 2: Агент 4 — «ты» в досье, ортогональность блоков и запрет отсечённых версий."""

from __future__ import annotations

import re

from backend.app import store
from backend.app.schemas import (
    FinalContextPayload,
    SwarmHypothesis,
    SwarmHypothesisDraft,
)
from backend.app.services import prompts, weight_engine
from backend.tests.conftest import CAREER_QUERY

# Третье лицо о собеседнике — именно эти конструкции ломали тон в живом тесте.
THIRD_PERSON_RE = re.compile(
    r"пользовател\w*|человек\s+(?:сам|выбрал|занят|скажет|считает)|у\s+человека|"
    r"человеку\s+|человеком\s+занят|чем\s+человек|клиент\w*\s+(?:сам|выбрал)",
    re.IGNORECASE,
)
SECOND_PERSON_RE = re.compile(
    r"\bты\b|\bтво\w+|\bтеб[ея]\b|выбери|проведи|выпиши|запиши|проверь|сделай|держи|считаешь|называешь",
    re.IGNORECASE,
)


def _swarm_with_eliminated(count: int = 8) -> list[SwarmHypothesis]:
    swarm = weight_engine.build_swarm(
        [
            SwarmHypothesisDraft(
                slice=["root_anomaly_and_reframing", "strategy_and_mechanics", "attribution_and_illusions", "hidden_context_and_payoff"][
                    i % 4
                ],
                title=f"Проверяемая версия {i}",
                description=f"Уникальное описание отсечённой версии номер {i} с деталями механики.",
                initial_priority=5,
            )
            for i in range(count)
        ],
        count,
    )
    for hypothesis in swarm[:3]:
        hypothesis.status = "eliminated"
        hypothesis.weight = 0.0
        hypothesis.description = "СЕКРЕТ_ОТСЕЧЁННОГО_МЕХАНИЗМА: эту формулировку модель видеть не должна."
    return swarm


def _context_of(client) -> FinalContextPayload:
    started = client.post("/api/session/start", json={"query": CAREER_QUERY}).json()
    calibrated = client.post(
        f"/api/session/{started['session_id']}/calibrate",
        json={"selected_chips": {}, "optional_answers": {}, "skipped": True},
    ).json()
    return FinalContextPayload.model_validate(calibrated["final_context_payload"])


def _diagnose(client) -> tuple[str, dict]:
    started = client.post("/api/session/start", json={"query": CAREER_QUERY}).json()
    session_id = started["session_id"]
    calibrated = client.post(
        f"/api/session/{session_id}/calibrate",
        json={"selected_chips": {}, "optional_answers": {}, "skipped": True},
    ).json()
    initial = client.post(f"/api/session/{session_id}/swarm/init", json={"hypotheses_count": 16}).json()
    probe = initial["probe"]
    snapshot = {
        **calibrated,
        "hypotheses_count": 16,
        "hypotheses_swarm": initial["hypotheses_swarm"],
        "stage": initial["stage"],
        "current_probe": probe,
        "probes_history": [],
    }
    for _ in range(6):
        answered = client.post(
            f"/api/session/{session_id}/probe",
            json={"option_ids": [probe["options"][0]["id"]], "free_text": "Просто не хочу больше ждать", "nothing_fits": False},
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


def _dossier(client, session_id: str, snapshot: dict | None = None) -> dict:
    response = client.post(
        f"/api/session/{session_id}/dossier/generate",
        json={"session_snapshot": snapshot} if snapshot else {},
    )
    assert response.status_code == 200, response.text
    return response.json()


def _blocks(payload: dict) -> dict[str, str]:
    return {block["id"]: block["content"] for block in payload["dossier"]["blocks"]}


# ───────────────────── 1. вход Агента 4: снятые версии и пропуски ─────────────────────


def test_dossier_input_keeps_excluded_hypotheses_as_titles_only(client):
    swarm = _swarm_with_eliminated()
    context = _context_of(client)
    prompt = prompts._dossier_inputs(context, store.load_profile(), swarm, [], None)

    assert "## EXCLUDED_HYPOTHESES (STRICTLY DO NOT USE OR MENTION)" in prompt
    eliminated = [h for h in swarm if h.status == "eliminated"]
    assert eliminated, "для теста нужны отсечённые гипотезы"
    for hypothesis in eliminated:
        assert hypothesis.title in prompt
    assert "СЕКРЕТ_ОТСЕЧЁННОГО_МЕХАНИЗМА" not in prompt
    # описания снятых версий не уезжают в JSON верхa роя
    assert '"eliminated"' not in prompt


def test_dossier_input_carries_not_provided_as_unknown(client):
    context = _context_of(client)
    prompt = prompts._dossier_inputs(context, store.load_profile(), _swarm_with_eliminated(), [], None)
    assert "## ПРОПУЩЕННЫЕ ПАРАМЕТРЫ (NOT_PROVIDED_BY_USER = неизвестность, НЕ ноль)" in prompt
    assert "NOT_PROVIDED_BY_USER" in prompt
    assert "доказанный ноль" in prompt


def test_agent4_prompts_demand_second_person_and_no_repeats(client):
    for mode in ("dossier", "deep_dive", "challenge"):
        system_prompt = prompts.agent4_system_prompt(mode)
        assert "ты" in system_prompt.lower()
        assert "«человек»" in system_prompt or "«человек»," in system_prompt
        assert "«пользователь»" in system_prompt
        assert "EXCLUDED_HYPOTHESES" in system_prompt
    dossier_prompt = prompts.agent4_system_prompt("dossier")
    assert "не более одного раза на всё досье" in dossier_prompt
    assert "Блоки — непересекающиеся зоны" in dossier_prompt
    assert "БЛОКИ ЭТОЙ СЕССИИ" in dossier_prompt
    assert "только корневой структурный диагноз" in dossier_prompt.lower()
    assert "не лезь сюда с психологией" in dossier_prompt.lower()
    assert "не пересказывай финансовую и ресурсную часть" in dossier_prompt.lower()
    assert "не пересказывай заново диагноз" in dossier_prompt.lower()
    # «только как проверенные тупики» больше не разрешение упоминать снятые
    assert "только как на проверенные тупики" not in dossier_prompt


def test_dossier_user_prompt_carries_new_rules(client):
    context = _context_of(client)
    prompt = prompts.agent4_dossier_user_prompt(context, store.load_profile(), _swarm_with_eliminated(), [], None)
    assert "только во втором лице" in prompt
    assert "EXCLUDED_HYPOTHESES" in prompt
    assert "одна и та же дословная цитата" in prompt
    assert "неизвестность, не ноль" in prompt


# ───────────────────── 2. mock-досье: тон, ортогональность, без снятых ─────────────────────


def test_mock_dossier_is_second_person(client):
    session_id, snapshot = _diagnose(client)
    blocks = _blocks(_dossier(client, session_id, snapshot))
    assert {"verdict", "reality_vs_strategy", "leverage_action"} <= set(blocks)
    assert len(blocks) <= 5
    assert "root_reframing" not in blocks
    assert sum(block_id in blocks for block_id in ("hidden_context", "failure_modes")) == 1
    for block_id, content in blocks.items():
        assert not THIRD_PERSON_RE.search(content), block_id
        assert SECOND_PERSON_RE.search(content), block_id


def test_mock_dossier_blocks_do_not_repeat_each_other(client):
    session_id, snapshot = _diagnose(client)
    blocks = _blocks(_dossier(client, session_id, snapshot))
    sentences: dict[str, str] = {}
    for block_id, content in blocks.items():
        for raw in re.split(r"(?<=[.!?])\s+|\n+", content):
            sentence = re.sub(r"\s+", " ", raw).strip(" -—*")
            if len(sentence) < 40:
                continue
            assert sentence not in sentences, f"повтор между {sentences.get(sentence)} и {block_id}: {sentence}"
            sentences[sentence] = block_id


def test_mock_dossier_uses_each_quote_once(client):
    session_id, snapshot = _diagnose(client)
    blocks = _blocks(_dossier(client, session_id, snapshot))
    text = "\n".join(blocks.values())
    # цитата либо входит в досье один раз, либо не входит вовсе (срез самообмана не подтверждён)
    assert text.count("Просто не хочу больше ждать") <= 1


def test_mock_dossier_does_not_mention_eliminated(client):
    session_id, snapshot = _diagnose(client)
    blocks = _blocks(_dossier(client, session_id, snapshot))
    text = "\n".join(blocks.values())
    for hypothesis in snapshot["hypotheses_swarm"]:
        if hypothesis["status"] == "eliminated":
            assert hypothesis["title"] not in text, hypothesis["title"]
    assert "отсечён" not in text.lower()
    assert "снята" not in text.lower() and "снято" not in text.lower()


def test_mock_notes_not_provided_as_unknown_in_dossier(client):
    session_id, snapshot = _diagnose(client)
    payload = _dossier(client, session_id, snapshot)
    note = payload["dossier"]["strategist_note"]
    assert "неизвестность, не ноль" in note
    assert "Пользователь" not in note


# ───────────────────── 3. deep_dive и challenge: тот же тон, без снятых ─────────────────────


def test_deep_dive_reply_is_second_person_and_has_no_eliminated(client):
    session_id, snapshot = _diagnose(client)
    _dossier(client, session_id, snapshot)
    responded = client.post(
        f"/api/session/{session_id}/dossier/block/verdict/react",
        json={"action": "deep_dive"},
    )
    assert responded.status_code == 200, responded.text
    reply = next(
        block for block in responded.json()["dossier"]["blocks"] if block["id"] == "verdict"
    )["interactions"][-1]["strategist_reply"]
    assert not THIRD_PERSON_RE.search(reply)
    assert SECOND_PERSON_RE.search(reply)
    assert "отсечён" not in reply.lower()


def test_challenge_resistance_is_second_person(client):
    session_id, snapshot = _diagnose(client)
    _dossier(client, session_id, snapshot)
    blocks = client.get(f"/api/session/{session_id}").json()["dossier"]["blocks"]
    block_id = next((b["id"] for b in blocks if b["id"] == "self_deception"), blocks[0]["id"])
    responded = client.post(
        f"/api/session/{session_id}/dossier/block/{block_id}/react",
        json={"action": "challenge", "user_note": "Мне кажется, дело не в этом"},
    )
    assert responded.status_code == 200, responded.text
    interaction = next(
        block for block in responded.json()["dossier"]["blocks"] if block["id"] == block_id
    )["interactions"][-1]
    assert interaction["mode"] == "resistance"
    assert not THIRD_PERSON_RE.search(interaction["strategist_reply"])
    assert SECOND_PERSON_RE.search(interaction["strategist_reply"])


def test_challenge_model_miss_is_second_person_and_keeps_rules(client):
    session_id, snapshot = _diagnose(client)
    _dossier(client, session_id, snapshot)
    responded = client.post(
        f"/api/session/{session_id}/dossier/block/reality_vs_strategy/react",
        json={
            "action": "challenge",
            "user_note": "С 1 марта я вышел на полставки: доход 150 000 ₽ и 3 свободных дня в неделю",
        },
    )
    assert responded.status_code == 200, responded.text
    interaction = next(
        block for block in responded.json()["dossier"]["blocks"] if block["id"] == "reality_vs_strategy"
    )["interactions"][-1]
    assert interaction["mode"] == "model_miss"
    assert interaction["updated_content"]
    for text in (interaction["strategist_reply"], interaction["updated_content"]):
        assert not THIRD_PERSON_RE.search(text)
        assert SECOND_PERSON_RE.search(text)
