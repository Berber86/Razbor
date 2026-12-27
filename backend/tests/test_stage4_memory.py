"""Итерация 4: Агент 5 (Memory_Consolidator), TTL, patch-математика и «Рентген профиля»."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest
from pydantic import ValidationError

from backend.app import store
from backend.app.schemas import (
    MemoryPatch,
    Trait,
    UserProfile,
)
from backend.app.services import profile_engine, prompts
from backend.tests.conftest import CAREER_QUERY

NOW = datetime(2026, 12, 25, 12, 0, tzinfo=timezone.utc)


# ─────────────────────────────── вспомогательное ─────────────────────────────


def _prepare(client) -> dict:
    started = client.post("/api/session/start", json={"query": CAREER_QUERY})
    assert started.status_code == 200, started.text
    session_id = started.json()["session_id"]
    calibrated = client.post(
        f"/api/session/{session_id}/calibrate",
        json={"selected_chips": {}, "optional_answers": {}, "skipped": True},
    )
    assert calibrated.status_code == 200, calibrated.text
    return calibrated.json()


def _diagnose(client) -> tuple[str, dict]:
    session = _prepare(client)
    session_id = session["session_id"]
    initial = client.post(f"/api/session/{session_id}/swarm/init", json={"hypotheses_count": 6}).json()
    snapshot = {
        **session,
        "hypotheses_count": initial["hypotheses_count"],
        "hypotheses_swarm": initial["hypotheses_swarm"],
        "stage": initial["stage"],
        "current_probe": initial["probe"],
        "probes_history": [],
    }
    probe = initial["probe"]
    for _ in range(6):
        data = client.post(
            f"/api/session/{session_id}/probe",
            json={"option_ids": [probe["options"][0]["id"]], "free_text": "", "nothing_fits": False},
        ).json()
        snapshot = {
            **snapshot,
            "hypotheses_swarm": data["hypotheses_swarm"],
            "probes_history": snapshot["probes_history"] + [data["applied"]],
            "current_probe": data["next_probe"],
            "diagnosis_summary": data["diagnosis_summary"],
            "stage": data["stage"],
        }
        if data["diagnosis_summary"]:
            return session_id, snapshot
        probe = data["next_probe"]
    raise AssertionError("воронка не остановилась за 6 зондов")


def _dossier(client, session_id: str) -> dict:
    response = client.post(f"/api/session/{session_id}/dossier/generate", json={})
    assert response.status_code == 200, response.text
    return response.json()


def _react(client, session_id: str, block_id: str, action: str, note: str | None = None) -> dict:
    body: dict = {"action": action}
    if note is not None:
        body["user_note"] = note
    response = client.post(f"/api/session/{session_id}/dossier/block/{block_id}/react", json=body)
    assert response.status_code == 200, response.text
    return response.json()


def _consolidate(client, session_id: str, force: bool = False) -> dict:
    response = client.post(f"/api/session/{session_id}/memory/consolidate", json={"force": force})
    assert response.status_code == 200, response.text
    return response.json()


def _ready_session(client) -> str:
    """Сессия с досье и двумя реакциями: подтверждение вердикта + оспаривание самообмана."""
    session_id, _ = _diagnose(client)
    payload = _dossier(client, session_id)
    _react(client, session_id, "verdict", "hit")
    blocks = [block["id"] for block in payload["dossier"]["blocks"]]
    block_id = next((bid for bid in blocks if bid == "self_deception"), blocks[-1])
    _react(
        client,
        session_id,
        block_id,
        "challenge",
        "Мне кажется, дело не в этом: просто сейчас не мой этап",
    )
    return session_id


def _profile_items(client, layer: str) -> dict[str, dict]:
    profile = client.get("/api/profile").json()
    return {item["id"]: item for item in profile[layer]}


# ─────────────────────────── чтение и миграция профиля ───────────────────────────


def test_profile_read_migrates_legacy_file(client):
    profile = client.get("/api/profile")
    assert profile.status_code == 200
    data = profile.json()

    assert len(data["traits_and_cognitive"]) == 5
    trait = data["traits_and_cognitive"][0]
    assert trait["evidence_count"] >= 1
    assert trait["source"] == "inferred"
    assert trait["created_at"] and trait["last_updated"]

    # старый вес 5 → high, старые категории → канон
    nuances = {item["id"]: item for item in data["life_nuances"]}
    assert nuances["L1"]["impact_weight"] == "high"
    assert nuances["L2"]["category"] == "obligations"
    assert nuances["L4"]["category"] == "career"
    assert nuances["L5"]["category"] == "health"
    # истёкший оффер не удалён, а помечен
    assert nuances["L6"]["is_expired"] is True
    assert nuances["L1"]["is_expired"] is False

    blind = data["blind_spots"][0]
    assert blind["hypothesis"].startswith("Возможно")
    assert blind["status"] == "latent"

    contradiction = data["contradictions_and_defenses"][0]
    assert contradiction["status"] == "active"
    assert 0.0 <= contradiction["resistance_level"] <= 1.0


def test_agent_prompts_separate_expired_facts(client):
    profile = store.load_profile()
    prompt = prompts.agent1_user_prompt("Хочу уйти из найма", profile, NOW)

    stale_section = prompt.split("## УСТАРЕВШИЕ ФАКТЫ")[1].split("## ПРОФИЛЬ ПОЛЬЗОВАТЕЛЯ")[0]
    assert "L6" in stale_section
    assert "L1" not in stale_section
    profile_section = prompt.split("## ПРОФИЛЬ ПОЛЬЗОВАТЕЛЯ (JSON)")[1].split("## ДАТА")[0]
    assert '"is_expired":true' in profile_section.replace(" ", "")
    # профиль остаётся читаемым для мока после добавления секции
    assert len(json.loads(profile_section.split("##")[0].strip())) == 8


def test_consolidate_requires_dossier(client):
    session_id, _ = _diagnose(client)
    response = client.post(f"/api/session/{session_id}/memory/consolidate", json={})
    assert response.status_code == 409
    assert "досье" in response.json()["detail"].lower()


# ───────────────────────────── консолидация памяти ─────────────────────────────


def test_consolidate_applies_patch_and_saves_profile(client):
    session_id = _ready_session(client)
    before = _profile_items(client, "traits_and_cognitive")

    response = _consolidate(client, session_id)
    consolidation = response["consolidation"]
    assert consolidation["status"] == "applied"
    assert consolidation["synced_interactions_count"] == 3
    assert consolidation["applied_diff"], "патч должен дать хотя бы одно изменение"
    assert len(consolidation["learnings_summary"]) >= 2

    kinds = {change["kind"] for change in consolidation["applied_diff"]}
    assert "added" in kinds or "reinforced" in kinds

    after = {item["id"]: item for item in response["profile"]["traits_and_cognitive"]}
    # Черты не дублируются: похожая формулировка усиливает существующую запись, а не создаёт новую.
    trait_changes = [change for change in consolidation["applied_diff"] if change["layer"] == "traits_and_cognitive"]
    assert trait_changes, "подтверждение вердикта должно отразиться на слое черт"
    assert len(after) >= len(before)
    for change in trait_changes:
        if change["kind"] == "added":
            assert after[change["item_id"]]["confidence"] == pytest.approx(0.55)
            assert after[change["item_id"]]["evidence_count"] == 1
        else:
            assert after[change["item_id"]]["evidence_count"] >= 2

    contradiction = {item["id"]: item for item in response["profile"]["contradictions_and_defenses"]}["C1"]
    # 15% базы + 25 пунктов за один challenge с вердиктом resistance — считает бэкенд, не модель.
    assert contradiction["resistance_level"] == pytest.approx(0.40)
    assert contradiction["evidence_count"] == 2

    stored = store.load_session(session_id)
    assert stored.memory_consolidation is not None
    assert stored.memory_consolidation.status == "applied"
    assert stored.stage == "memory_synced"
    assert [event.step for event in stored.events].count("memory_consolidated") == 1

    # профиль записан именно в изменяемый state-файл
    assert json.loads(client.profile_state.read_text(encoding="utf-8"))["updated_at"] is not None


def test_consolidate_without_new_interactions_is_cached(client):
    session_id = _ready_session(client)
    _consolidate(client, session_id)
    c1_after_first = _profile_items(client, "contradictions_and_defenses")["C1"]

    second = _consolidate(client, session_id)
    assert second["consolidation"]["status"] == "cached"
    assert second["llm"] == []
    c1_after_second = {item["id"]: item for item in second["profile"]["contradictions_and_defenses"]}["C1"]
    assert c1_after_second["resistance_level"] == c1_after_first["resistance_level"]
    assert c1_after_second["evidence_count"] == c1_after_first["evidence_count"]


def test_reconsolidation_after_new_reaction_does_not_double_count(client):
    session_id = _ready_session(client)
    first = _consolidate(client, session_id)
    traits_after_first = {item["id"]: item for item in first["profile"]["traits_and_cognitive"]}
    c1_after_first = {item["id"]: item for item in first["profile"]["contradictions_and_defenses"]}["C1"]

    # новая реакция → подпись сессии меняется, кэш больше не срабатывает
    _react(client, session_id, "reality_vs_strategy", "hit")
    second = _consolidate(client, session_id)
    assert second["consolidation"]["status"] == "applied"

    traits_after_second = {item["id"]: item for item in second["profile"]["traits_and_cognitive"]}
    # старые записи не продублировались: количество добавленных черт не выросло на две сессии
    assert set(traits_after_first) <= set(traits_after_second)
    assert len(traits_after_second) - len(traits_after_first) <= 1

    c1_after_second = {item["id"]: item for item in second["profile"]["contradictions_and_defenses"]}["C1"]
    assert c1_after_second["evidence_count"] == c1_after_first["evidence_count"]
    assert c1_after_second["resistance_level"] == pytest.approx(c1_after_first["resistance_level"])


def test_force_reconsolidation_is_deterministic(client):
    session_id = _ready_session(client)
    first = _consolidate(client, session_id)
    forced = _consolidate(client, session_id, force=True)

    assert forced["consolidation"]["status"] == "applied"
    assert len(forced["llm"]) == 1
    assert [change["item_id"] for change in forced["consolidation"]["applied_diff"]] == [
        change["item_id"] for change in first["consolidation"]["applied_diff"]
    ]
    assert {item["id"]: item["confidence"] for item in forced["profile"]["traits_and_cognitive"]} == {
        item["id"]: item["confidence"] for item in first["profile"]["traits_and_cognitive"]
    }


def test_manual_edit_survives_reconsolidation(client):
    session_id = _ready_session(client)
    first = _consolidate(client, session_id)
    added_id = next(
        change["item_id"] for change in first["consolidation"]["applied_diff"] if change["layer"] == "traits_and_cognitive"
    )

    patched = client.patch(
        f"/api/profile/traits_and_cognitive/{added_id}",
        json={"label": "Ручная формулировка: откладывает запуск, пока нет гарантии", "confidence": 0.9},
    )
    assert patched.status_code == 200

    _react(client, session_id, "reality_vs_strategy", "hit")
    second = _consolidate(client, session_id, force=True)
    trait = {item["id"]: item for item in second["profile"]["traits_and_cognitive"]}[added_id]
    assert trait["label"] == "Ручная формулировка: откладывает запуск, пока нет гарантии"
    assert trait["confidence"] == pytest.approx(0.9)
    assert trait["source"] == "user_edited"


def test_deleted_item_is_not_resurrected(client):
    session_id = _ready_session(client)
    first = _consolidate(client, session_id)
    added_id = next(
        change["item_id"] for change in first["consolidation"]["applied_diff"] if change["layer"] == "traits_and_cognitive"
    )
    assert client.delete(f"/api/profile/traits_and_cognitive/{added_id}").status_code == 200

    blocks = [block["id"] for block in _dossier(client, session_id)["dossier"]["blocks"]]
    _react(client, session_id, next(bid for bid in blocks if bid != "verdict"), "hit")
    second = _consolidate(client, session_id, force=True)
    assert added_id not in {item["id"] for item in second["profile"]["traits_and_cognitive"]}


# ───────────────────────────── TTL и patch-математика ─────────────────────────────


def test_ttl_by_category():
    assert profile_engine.compute_expires("health", now=NOW) == NOW + timedelta(days=14)
    assert profile_engine.compute_expires("finance", now=NOW) == NOW + timedelta(days=90)
    assert profile_engine.compute_expires("career", now=NOW) == NOW + timedelta(days=90)
    assert profile_engine.compute_expires("relationships", now=NOW) == NOW + timedelta(days=180)
    assert profile_engine.compute_expires("obligations", now=NOW) == NOW + timedelta(days=180)
    explicit = NOW + timedelta(days=5)
    assert profile_engine.compute_expires("health", now=NOW, explicit=explicit) == explicit
    assert profile_engine.compute_expires("health", now=NOW, ttl_days_override=30) == NOW + timedelta(days=30)


def test_trait_math_add_reinforce_weaken():
    profile = UserProfile(user_id="u1", traits_and_cognitive=[Trait(id="T1", label="Черта", confidence=0.60)])
    added, warnings = profile_engine.apply_patch(
        profile,
        MemoryPatch.model_validate({"trait_ops": [{"op": "add", "label": "Новая черта", "reason": "тест"}]}),
        NOW,
    )
    assert not warnings
    assert added[0].item_id == "T2"
    assert profile.traits_and_cognitive[1].confidence == pytest.approx(0.55)

    profile_engine.apply_patch(profile, MemoryPatch.model_validate({"trait_ops": [{"op": "reinforce", "item_id": "T1", "reason": "тест"}]}), NOW)
    assert profile.traits_and_cognitive[0].confidence == pytest.approx(0.60 + (1 - 0.60) * 0.25)
    assert profile.traits_and_cognitive[0].evidence_count == 2

    profile_engine.apply_patch(profile, MemoryPatch.model_validate({"trait_ops": [{"op": "weaken", "item_id": "T1", "reason": "тест"}]}), NOW)
    assert profile.traits_and_cognitive[0].confidence == pytest.approx(round((0.60 + 0.40 * 0.25) * 0.70, 4))


def test_patch_skips_unknown_id_and_reports_warning():
    profile = UserProfile(user_id="u1", traits_and_cognitive=[Trait(id="T1", label="Черта", confidence=0.6)])
    changes, warnings = profile_engine.apply_patch(
        profile,
        MemoryPatch.model_validate({"trait_ops": [{"op": "reinforce", "item_id": "T99", "reason": "нет такой"}]}),
        NOW,
    )
    assert changes == []
    assert warnings and "T99" in warnings[0]


def test_operations_require_ids_and_reason():
    with pytest.raises(ValidationError):
        MemoryPatch.model_validate({"trait_ops": [{"op": "reinforce", "reason": "без id"}]})
    with pytest.raises(ValidationError):
        MemoryPatch.model_validate({"nuance_ops": [{"op": "add", "fact": "без категории", "reason": "тест"}]})
    with pytest.raises(ValidationError):
        MemoryPatch.model_validate({"contradiction_ops": [{"op": "add", "declared": "x", "reason": "тест"}]})
    with pytest.raises(ValidationError):
        MemoryPatch.model_validate({"blind_spot_ops": [{"op": "add", "domain": "x", "reason": "тест"}]})


def test_agent5_missing_reason_is_warning_not_rejection(client):
    from backend.app.services import memory_consolidator

    strict = memory_consolidator._strict_patch_model()
    patch = strict.model_validate({"trait_ops": [{"op": "reinforce", "item_id": "T1"}]})
    assert patch.operations_count() == 1
    assert any("reason" in warning for warning in memory_consolidator.patch_warnings(patch))

    ok = strict.model_validate(
        {"trait_ops": [{"op": "reinforce", "item_id": "T1", "reason": "два зонда подтвердили"}]}
    )
    assert ok.operations_count() == 1
    assert memory_consolidator.patch_warnings(ok) == []


# ───────────────────────────── CRUD «Рентгена профиля» ─────────────────────────────


def test_create_nuance_sets_verified_and_ttl(client):
    created = client.post(
        "/api/profile/nuances",
        json={"category": "health", "fact": "Спит по 5 часов, к вечеру выгорание", "impact_weight": "high"},
    )
    assert created.status_code == 200, created.text
    body = created.json()
    item_id = body["item_id"]
    assert body["message"].startswith(f"Факт {item_id}")
    nuance = next(item for item in body["profile"]["life_nuances"] if item["id"] == item_id)
    assert nuance["verified_by_user"] is True
    assert nuance["impact_weight"] == "high"
    created_at = datetime.fromisoformat(nuance["created_at"].replace("Z", "+00:00"))
    expires_at = datetime.fromisoformat(nuance["expires_at"].replace("Z", "+00:00"))
    assert 13 <= (expires_at - created_at).days <= 15


def test_create_nuance_with_explicit_ttl_and_no_expiry(client):
    week = client.post(
        "/api/profile/nuances",
        json={"category": "finance", "fact": "Резерв на 6 недель", "ttl_days": 42},
    ).json()
    week_item = next(item for item in week["profile"]["life_nuances"] if item["id"] == week["item_id"])
    created_at = datetime.fromisoformat(week_item["created_at"].replace("Z", "+00:00"))
    expires_at = datetime.fromisoformat(week_item["expires_at"].replace("Z", "+00:00"))
    assert (expires_at - created_at).days == 42

    forever = client.post(
        "/api/profile/nuances",
        json={"category": "obligations", "fact": "Ипотека до 2038 года", "expires_at": None, "ttl_days": 1},
    ).json()
    forever_item = next(item for item in forever["profile"]["life_nuances"] if item["id"] == forever["item_id"])
    assert forever_item["expires_at"] is not None  # TTL по категории, если явная дата не задана


def test_patch_all_layers(client):
    trait = client.patch("/api/profile/traits_and_cognitive/T2", json={"label": "Перфекционизм на выходе", "confidence": 0.8})
    assert trait.status_code == 200
    saved = {item["id"]: item for item in trait.json()["profile"]["traits_and_cognitive"]}["T2"]
    assert saved["label"] == "Перфекционизм на выходе"
    assert saved["confidence"] == pytest.approx(0.8)
    assert saved["source"] == "user_edited"

    nuance = client.patch("/api/profile/life_nuances/L5", json={"impact_weight": "high", "extend_ttl": True})
    assert nuance.status_code == 200
    nuance_saved = {item["id"]: item for item in nuance.json()["profile"]["life_nuances"]}["L5"]
    assert nuance_saved["impact_weight"] == "high"
    assert nuance_saved["verified_by_user"] is True
    assert nuance_saved["is_expired"] is False

    contradiction = client.patch("/api/profile/contradictions_and_defenses/C2", json={"status": "resolved"})
    assert contradiction.status_code == 200
    assert {item["id"]: item for item in contradiction.json()["profile"]["contradictions_and_defenses"]}["C2"]["status"] == "resolved"

    blind = client.patch("/api/profile/blind_spots/B1", json={"status": "rejected", "hypothesis": "Не про меня"})
    assert blind.status_code == 200
    blind_saved = {item["id"]: item for item in blind.json()["profile"]["blind_spots"]}["B1"]
    assert blind_saved["status"] == "rejected"
    assert blind_saved["hypothesis"] == "Не про меня"


def test_memory_editor_rich_fields(client):
    """Правки из окна памяти: категория/TTL факта, текст противоречия, домен и уверенность слепой зоны."""
    nuance = client.patch(
        "/api/profile/life_nuances/L1",
        json={"fact": "Резерв вырос до трёх месяцев", "category": "finance"},
    )
    assert nuance.status_code == 200, nuance.text
    fact = {item["id"]: item for item in nuance.json()["profile"]["life_nuances"]}["L1"]
    assert fact["fact"] == "Резерв вырос до трёх месяцев"
    assert fact["category"] == "finance"
    assert fact["is_expired"] is False

    contradiction = client.patch(
        "/api/profile/contradictions_and_defenses/C1",
        json={
            "declared": "Готов начать сразу",
            "observed_pattern": "Третий год переносит старт",
            "defense_mechanism": "Ждёт идеального момента",
            "resistance_level": 0.7,
        },
    )
    assert contradiction.status_code == 200, contradiction.text
    saved = {item["id"]: item for item in contradiction.json()["profile"]["contradictions_and_defenses"]}["C1"]
    assert saved["declared"] == "Готов начать сразу"
    assert saved["observed_pattern"] == "Третий год переносит старт"
    assert saved["defense_mechanism"] == "Ждёт идеального момента"
    assert saved["resistance_level"] == pytest.approx(0.7)

    blind = client.patch(
        "/api/profile/blind_spots/B1",
        json={"domain": "деньги", "hypothesis": "Боится потерять стабильность", "confidence": 0.65},
    )
    assert blind.status_code == 200, blind.text
    blind_saved = {item["id"]: item for item in blind.json()["profile"]["blind_spots"]}["B1"]
    assert blind_saved["domain"] == "деньги"
    assert blind_saved["confidence"] == pytest.approx(0.65)


def test_delete_from_any_layer_and_tombstone(client):
    for layer, item_id in (
        ("traits_and_cognitive", "T5"),
        ("life_nuances", "L4"),
        ("contradictions_and_defenses", "C3"),
        ("blind_spots", "B3"),
    ):
        response = client.delete(f"/api/profile/{layer}/{item_id}")
        assert response.status_code == 200, response.text
        assert item_id not in {item["id"] for item in response.json()["profile"][layer]}

    stored = json.loads(client.profile_state.read_text(encoding="utf-8"))
    tombstoned = {(item["layer"], item["item_id"]) for item in stored["deleted_items"]}
    assert ("life_nuances", "L4") in tombstoned


def test_crud_rejects_bad_layer_field_and_status(client):
    assert client.patch("/api/profile/life_nuances/H1", json={"fact": "нет такого"}).status_code == 404
    assert client.patch("/api/profile/unknown_layer/T1", json={"label": "x"}).status_code == 404
    bad_field = client.patch("/api/profile/life_nuances/L1", json={"status": "resolved"})
    assert bad_field.status_code == 422
    bad_status = client.patch("/api/profile/contradictions_and_defenses/C1", json={"status": "всё_сложно"})
    assert bad_status.status_code == 422
    empty = client.patch("/api/profile/traits_and_cognitive/T1", json={})
    assert empty.status_code == 422


def test_health_reports_memory_layer(client):
    health = client.get("/api/health").json()
    assert health["stage"] == "04_memory"
    assert health["memory_layers"] == [
        "traits_and_cognitive",
        "life_nuances",
        "contradictions_and_defenses",
        "blind_spots",
        "assets_and_superpowers",
    ]
    assert health["profile_state_path"].endswith("user_profile.json")
    assert health["llm_timeout_seconds"] == health["agent5_timeout_seconds"] == 170


def test_agent5_prompt_contains_all_signal_sources(client):
    session_id, snapshot = _diagnose(client)
    dossier = _dossier(client, session_id)
    session = store.load_session(session_id)
    prompt = prompts.agent5_user_prompt(
        session.final_context_payload,
        store.load_profile(),
        session.hypotheses_swarm,
        session.probes_history,
        session.diagnosis_summary,
        session.dossier,
    )
    for marker in (
        "## РЕЖИМ\n\nmemory",
        "## ФИНАЛЬНЫЙ КОНТЕКСТ (JSON)",
        "## ПРОФИЛЬ ПОЛЬЗОВАТЕЛЯ (JSON)",
        "## РАДАР: ИЕРАРХИЯ ПРАВДЫ (JSON)",
        "## ИСТОРИЯ ЗОНДОВ (JSON)",
        "## ДИАГНОСТИКА (JSON)",
        "## ФИНАЛЬНОЕ ДОСЬЕ И РЕАКЦИИ (JSON)",
    ):
        assert marker in prompt
    assert "eliminated" in prompt
    assert dossier["dossier"]["blocks"][0]["id"] in prompt


# ───────────────────────── сквозной цикл: память влияет на следующую сессию ─────────────────────────


def test_learned_fact_is_offered_for_confirmation_not_hidden(client):
    query = "Хочу уйти из найма в свой продукт, но третий год не решаюсь"
    first = client.post("/api/session/start", json={"query": query}).json()
    first_groups = [group["id"] for group in first["calibration_schema"]["chip_groups"]]
    assert first_groups, "калибровка не может быть пустой"

    created = client.post(
        "/api/profile/nuances",
        json={
            "category": "career",
            "fact": "Запасной вариант: оффер от конкурента лежит на столе до марта",
            "impact_weight": "high",
        },
    )
    assert created.status_code == 200
    nuance_id = created.json()["item_id"]

    second = client.post("/api/session/start", json={"query": query}).json()
    parameters = " ".join(group["parameter"].lower() for group in second["calibration_schema"]["chip_groups"])
    assert "план б" not in parameters, "абстрактный «план Б» — материал парадоксов, а не чипс калибровки"
    assert [group["id"] for group in second["calibration_schema"]["chip_groups"]] == first_groups
    assert nuance_id in {item["id"] for item in created.json()["profile"]["life_nuances"]}
    assert (
        second["profile_summary"]["current_facts_count"]
        == first["profile_summary"]["current_facts_count"] + 1
    ), "новая сессия должна видеть выросший профиль"


def test_next_session_prompts_contain_new_memory(client):
    session_id = _ready_session(client)
    consolidated = _consolidate(client, session_id)
    new_trait = next(
        change["item_id"]
        for change in consolidated["consolidation"]["applied_diff"]
        if change["layer"] == "traits_and_cognitive"
    )
    trait_label = {item["id"]: item for item in consolidated["profile"]["traits_and_cognitive"]}[new_trait]["label"]

    session = store.load_session(session_id)
    profile = store.load_profile()
    swarm_prompt = prompts.agent2_user_prompt(session.final_context_payload, profile, 8, 2)
    dossier_prompt = prompts.agent4_dossier_user_prompt(
        session.final_context_payload,
        profile,
        session.hypotheses_swarm,
        session.probes_history,
        session.diagnosis_summary,
    )
    assert new_trait in swarm_prompt and new_trait in dossier_prompt
    assert trait_label[:40] in swarm_prompt
    # усиленное противоречие тоже видно следующей сессии
    assert "C1" in swarm_prompt
    assert '"resistance_level":0.4' in swarm_prompt.replace(" ", "")
