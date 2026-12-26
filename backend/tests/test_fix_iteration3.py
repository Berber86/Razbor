"""Фикс-итерация 3: Агент 5 — чистые черты, честное сопротивление, защита от фантомных фактов."""

from __future__ import annotations

import pytest

from backend.app import store
from backend.app.schemas import MemoryPatch, SessionFile
from backend.app.services import memory_flow, profile_engine, prompts
from backend.tests.conftest import CAREER_QUERY

CASE_WORDS = ("найм", "наём", "оффер", "продукт", "проект", "клиент", "партн", "зарплат", "вилк", "резюме")


def _diagnose(client) -> tuple[str, dict]:
    started = client.post("/api/session/start", json={"query": CAREER_QUERY}).json()
    session_id = started["session_id"]
    calibrated = client.post(
        f"/api/session/{session_id}/calibrate",
        json={"selected_chips": {}, "optional_answers": {}, "skipped": True},
    ).json()
    initial = client.post(f"/api/session/{session_id}/swarm/init", json={"hypotheses_count": 6}).json()
    probe = initial["probe"]
    snapshot = {
        **calibrated,
        "hypotheses_count": 6,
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


def _react(client, session_id: str, block_id: str, payload: dict) -> dict:
    response = client.post(f"/api/session/{session_id}/dossier/block/{block_id}/react", json=payload)
    assert response.status_code == 200, response.text
    return response.json()


def _consolidate(client, session_id: str) -> dict:
    response = client.post(f"/api/session/{session_id}/memory/consolidate", json={})
    assert response.status_code == 200, response.text
    return response.json()


def _content_block_id(client, session_id: str) -> str:
    """Первый содержательный блок этой сессии: набор блоков адаптивный."""
    blocks = client.get(f"/api/session/{session_id}").json()["dossier"]["blocks"]
    return next((block["id"] for block in blocks if block["id"] == "self_deception"), blocks[0]["id"])


def _session_for_filters(client) -> SessionFile:
    session_id, snapshot = _diagnose(client)
    _dossier(client, session_id, snapshot)
    return store.load_session(session_id)


# ───────────────────── 1. детерминированный resistance_level ─────────────────────


def test_resistance_level_is_computed_from_session_events():
    base = profile_engine.ResistanceEvidence()
    assert base.level() == pytest.approx(0.15)

    one_challenge = profile_engine.ResistanceEvidence(challenges=1)
    assert one_challenge.level() == pytest.approx(0.40)

    two_denials = profile_engine.ResistanceEvidence(denials=2)
    assert two_denials.level() == pytest.approx(0.65)

    acknowledged = profile_engine.ResistanceEvidence(acknowledged=True)
    assert acknowledged.level() == pytest.approx(0.10)

    capped = profile_engine.ResistanceEvidence(challenges=4, denials=4)
    assert capped.level() == pytest.approx(0.95)


def test_contradiction_add_uses_backend_level_not_fifty_percent():
    profile = store.load_profile()
    patch = MemoryPatch.model_validate(
        {
            "contradiction_ops": [
                {
                    "op": "add",
                    "declared": "Хочу начать",
                    "observed_pattern": "За год ни одного проверяемого шага",
                    "defense_mechanism": "Объяснение вместо действия",
                    "reason": "цель против отсутствия шагов",
                }
            ]
        }
    )
    changes, warnings = profile_engine.apply_patch(profile, patch)
    assert not warnings
    added = next(item for item in profile.contradictions_and_defenses if item.declared == "Хочу начать")
    assert added.resistance_level == pytest.approx(0.15)
    assert "фактов сопротивления в сессии: 0" in changes[0].text


def test_contradiction_reinforce_does_not_inflate_without_new_events():
    profile = store.load_profile()
    patch = MemoryPatch.model_validate(
        {"contradiction_ops": [{"op": "reinforce", "item_id": "C1", "reason": "повторная защита"}]}
    )
    profile_engine.apply_patch(profile, patch)
    c1 = next(item for item in profile.contradictions_and_defenses if item.id == "C1")
    # легаси-запись без споров читается как 15%, и reinforce без событий её не накручивает
    assert c1.resistance_level == pytest.approx(0.15)

    evidence = profile_engine.ResistanceEvidence(challenges=1)
    profile_engine.apply_patch(profile, patch, evidence=evidence)
    c1 = next(item for item in profile.contradictions_and_defenses if item.id == "C1")
    assert c1.resistance_level == pytest.approx(0.40)


def test_resistance_evidence_ignores_miss_all_and_probe_disagreement(client):
    session = _session_for_filters(client)
    evidence = memory_flow.resistance_evidence(session)
    assert evidence.challenges == 0 and evidence.denials == 0 and not evidence.acknowledged

    # «всё мимо» и спор в свободном тексте — промах модели/несогласие с карточкой,
    # а не сопротивление: счётчик denials остаётся нулевым.
    session.probes_history[0].answer.nothing_fits = True
    session.probes_history[0].answer.free_text = "Нет, это не про это"
    assert memory_flow.resistance_evidence(session).denials == 0

    # «признание» привязано к блоку самообмана: в адаптивном наборе его может не быть
    self_deception = next((block for block in session.dossier.blocks if block.id == "self_deception"), None)
    if self_deception is not None:
        self_deception.feedback = "hit"
        assert memory_flow.resistance_evidence(session).acknowledged is True
    else:
        assert memory_flow.resistance_evidence(session).acknowledged is False


# ───────────────────── 2. фильтры качества памяти ─────────────────────


def test_sanitize_drops_traits_with_case_vocabulary(client):
    session = _session_for_filters(client)
    base = store.load_profile()
    patch = MemoryPatch.model_validate(
        {
            "trait_ops": [
                {
                    "op": "add",
                    "label": "Сравнивает реальный проект с воображаемой работой, не имея ни оффера, ни вилки",
                    "reason": "досье",
                },
                {
                    "op": "add",
                    "label": "Склонен блокировать решение, сравнивая реальный вариант с абстрактной альтернативой",
                    "reason": "досье",
                },
            ]
        }
    )
    cleaned, warnings = memory_flow.sanitize_patch(patch, session, base)
    labels = [op.label for op in cleaned.trait_ops]
    assert all("оффер" not in label and "проект" not in label for label in labels)
    assert any("альтернативой" in label for label in labels)
    assert any("предметной лексики" in warning for warning in warnings)


def test_sanitize_dedupes_and_limits_traits(client):
    session = _session_for_filters(client)
    base = store.load_profile()
    existing_label = base.traits_and_cognitive[0].label
    patch = MemoryPatch.model_validate(
        {
            "trait_ops": [
                {"op": "add", "label": existing_label, "reason": "досье"},
                {"op": "add", "label": "Склонен откладывать выбор, пока не появится внешняя гарантия", "reason": "досье"},
                {"op": "add", "label": "Склонен менять тактику вместо правила игры", "reason": "досье"},
                {"op": "add", "label": "Склонен путать подготовку с движением к результату", "reason": "досье"},
            ]
        }
    )
    cleaned, warnings = memory_flow.sanitize_patch(patch, session, base)
    adds = [op for op in cleaned.trait_ops if op.op == "add"]
    reinforces = [op for op in cleaned.trait_ops if op.op == "reinforce"]
    assert len(adds) <= memory_flow.MAX_TRAITS_PER_SESSION
    assert reinforces and reinforces[0].item_id == base.traits_and_cognitive[0].id
    # лишние формулировки отбрасываются: либо предупреждением о лимите, либо дедупликацией
    assert len(cleaned.trait_ops) <= len(patch.trait_ops)


def test_sanitize_drops_trait_that_duplicates_life_nuance(client):
    session = _session_for_filters(client)
    base = store.load_profile()
    fact = base.life_nuances[2].fact
    patch = MemoryPatch.model_validate(
        {"trait_ops": [{"op": "add", "label": f"Держит в паузе: {fact}", "reason": "досье"}]}
    )
    cleaned, warnings = memory_flow.sanitize_patch(patch, session, base)
    assert cleaned.trait_ops == []
    assert any("дублирует факт реальности" in warning for warning in warnings)


def test_sanitize_drops_phantom_absence_fact(client):
    session = _session_for_filters(client)
    base = store.load_profile()
    assert any(item.field == "track_record" for item in session.final_context_payload.not_provided)
    patch = MemoryPatch.model_validate(
        {
            "nuance_ops": [
                {
                    "op": "add",
                    "category": "finance",
                    "fact": "Финансовой подушки нет",
                    "impact_weight": "high",
                    "reason": "пропуск калибровки",
                }
            ]
        }
    )
    cleaned, warnings = memory_flow.sanitize_patch(patch, session, base)
    assert cleaned.nuance_ops == []
    assert any("NOT_PROVIDED_BY_USER" in warning for warning in warnings)


def test_sanitize_keeps_absence_fact_when_user_said_it(client):
    session = _session_for_filters(client)
    session.raw_query = "Подушки нет, денег ноль, живу на остаток"
    base = store.load_profile()
    patch = MemoryPatch.model_validate(
        {
            "nuance_ops": [
                {
                    "op": "add",
                    "category": "finance",
                    "fact": "Финансовой подушки нет",
                    "impact_weight": "high",
                    "reason": "сказал сам в запросе",
                }
            ]
        }
    )
    cleaned, warnings = memory_flow.sanitize_patch(patch, session, base)
    assert len(cleaned.nuance_ops) == 1
    assert not warnings


def test_sanitize_drops_contradiction_built_from_card_label(client):
    session = _session_for_filters(client)
    base = store.load_profile()
    option_label = session.probes_history[0].probe.options[0].label
    patch = MemoryPatch.model_validate(
        {
            "contradiction_ops": [
                {
                    "op": "add",
                    "declared": option_label,
                    "observed_pattern": "Ни одного шага за сессию",
                    "defense_mechanism": "Объяснение вместо действия",
                    "reason": "карточка зонда",
                }
            ]
        }
    )
    cleaned, warnings = memory_flow.sanitize_patch(patch, session, base)
    assert cleaned.contradiction_ops == []
    assert any("карточки" in warning for warning in warnings)


def test_sanitize_limits_nuances(client):
    session = _session_for_filters(client)
    base = store.load_profile()
    patch = MemoryPatch.model_validate(
        {
            "nuance_ops": [
                {
                    "op": "add",
                    "category": "finance",
                    "fact": f"Новый факт реальности номер {index}: срок сдвинулся на {index} месяца",
                    "impact_weight": "medium",
                    "reason": "сессия",
                }
                for index in range(5)
            ]
        }
    )
    cleaned, _ = memory_flow.sanitize_patch(patch, session, base)
    assert len(cleaned.nuance_ops) == memory_flow.MAX_NUANCES_PER_SESSION


# ───────────────────── 3. промпт Агента 5 ─────────────────────


def test_agent5_prompt_carries_memory_quality_rules(client):
    system_prompt = prompts.agent5_system_prompt()
    assert "Граница слоёв" in system_prompt
    assert "Запрещена предметная лексика кейса" in system_prompt
    assert "1–2 новых черт" in system_prompt
    assert "1–3 новых фактов" in system_prompt
    assert "NOT_PROVIDED_BY_USER" in system_prompt
    assert "resistance_level` **не указывай" in system_prompt or "не указывай" in system_prompt
    assert "формулировкой карточки" in system_prompt

    session = _session_for_filters(client)
    user_prompt = prompts.agent5_user_prompt(
        session.final_context_payload,
        store.load_profile(),
        session.hypotheses_swarm,
        session.probes_history,
        session.diagnosis_summary,
        session.dossier,
        raw_query=session.raw_query,
    )
    assert "## ЗАПРОС ПОЛЬЗОВАТЕЛЯ (ДОСЛОВНО)" in user_prompt
    assert "## ПРОПУЩЕННЫЕ ПАРАМЕТРЫ (NOT_PROVIDED_BY_USER = неизвестность, НЕ ноль)" in user_prompt
    assert "resistance_level` не указывай" in user_prompt


# ───────────────────── 4. сквозная консолидация ─────────────────────


def test_consolidation_without_behavioural_gap_does_not_invent_contradiction(client):
    """Рациональное уточнение без сопротивления и без признания «шагов нет» — не повод для C-записи."""
    session_id, snapshot = _diagnose(client)
    _dossier(client, session_id, snapshot)
    _react(client, session_id, "verdict", {"action": "hit"})
    # Оспаривание с новым фактом — это не сопротивление, а уточнение; уровень остаётся базовым.
    _react(
        client,
        session_id,
        _content_block_id(client, session_id),
        {"action": "challenge", "user_note": "Причина не в самообмане: с 1 марта я вышел на полставки"},
    )
    response = _consolidate(client, session_id)
    added = [
        change for change in response["consolidation"]["applied_diff"]
        if change["layer"] == "contradictions_and_defenses" and change["op"] == "add"
    ]
    assert added == [], response["consolidation"]["applied_diff"]
    contradictions = {item["id"]: item for item in response["profile"]["contradictions_and_defenses"]}
    assert contradictions["C1"]["resistance_level"] == pytest.approx(0.15)


def test_consolidation_keeps_traits_abstract_and_facts_grounded(client):
    session_id, snapshot = _diagnose(client)
    _dossier(client, session_id, snapshot)
    _react(client, session_id, "verdict", {"action": "hit"})
    _react(
        client,
        session_id,
        _content_block_id(client, session_id),
        {"action": "challenge", "user_note": "Мне кажется, дело не в этом"},
    )
    response = _consolidate(client, session_id)

    traits = response["profile"]["traits_and_cognitive"]
    for trait in traits:
        label = trait["label"].lower()
        assert not any(word in label for word in CASE_WORDS), trait["label"]

    not_provided = {item.field for item in store.load_session(session_id).final_context_payload.not_provided}
    assert not_provided
    facts = " ".join(item["fact"].lower() for item in response["profile"]["life_nuances"])
    for phantom in ("подушки нет", "денег ноль", "запаса нет", "резерва нет"):
        assert phantom not in facts


def test_resistance_level_reaches_profile_view(client):
    session_id, snapshot = _diagnose(client)
    _dossier(client, session_id, snapshot)
    _react(
        client,
        session_id,
        _content_block_id(client, session_id),
        {"action": "challenge", "user_note": "Просто сейчас не мой этап"},
    )
    _consolidate(client, session_id)
    profile = client.get("/api/profile").json()
    c1 = {item["id"]: item for item in profile["contradictions_and_defenses"]}["C1"]
    assert c1["resistance_level"] == pytest.approx(0.40)
    # «Рентген профиля» печатает процент: 0.40 → 40%
    assert f"{round(c1['resistance_level'] * 100)}%" == "40%"
