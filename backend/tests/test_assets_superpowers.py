"""Шаг 2/3: пятый слой памяти — активы и суперсилы."""

from __future__ import annotations

import json
from datetime import datetime, timezone

from backend.app import store
from backend.app.schemas import (
    AssetAndSuperpower,
    AssetOp,
    MemoryPatch,
    SessionFile,
    UserProfile,
)
from backend.app.services import mock_llm, profile_engine
from backend.app.services.memory_flow import sanitize_patch

NOW = datetime(2026, 12, 25, 12, 0, tzinfo=timezone.utc)


def _asset(asset_id: str = "A1", **overrides) -> AssetAndSuperpower:
    payload = {
        "id": asset_id,
        "category": "traction",
        "asset": "Довёл прототип до 30 показов без бюджета",
        "leverage_potential": "Проверить платёжеспособный спрос до увольнения",
        "evidence": "30 показов, 3 активных пользователя, 0 оплат",
        "confidence": 0.65,
    }
    payload.update(overrides)
    return AssetAndSuperpower(**payload)


def test_legacy_profile_without_assets_reads_as_empty_layer(client):
    raw = json.loads(client.profile_state.read_text(encoding="utf-8"))
    raw.pop("assets_and_superpowers", None)
    client.profile_state.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")

    view = client.get("/api/profile").json()
    assert view["assets_and_superpowers"] == []
    assert client.get("/api/health").json()["profile_modes"]["demo"]["assets_count"] == 0


def test_serializer_exposes_assets_as_explicit_block():
    profile = UserProfile(user_id="u_assets", assets_and_superpowers=[_asset()])
    payload = json.loads(store.serialize_full_profile_for_llm(profile, now=NOW))

    assert "assets_and_superpowers" in payload
    assert payload["assets_and_superpowers"][0]["id"] == "A1"
    assert payload["assets_and_superpowers"][0]["category_label"] == "трекшн"
    assert payload["assets_and_superpowers"][0]["evidence"].startswith("30 показов")


def test_asset_math_add_reinforce_update_archive():
    profile = UserProfile(user_id="u_assets")
    patch = MemoryPatch(
        asset_ops=[
            AssetOp(
                op="add",
                category="traction",
                asset="Довёл прототип до 30 показов без бюджета",
                leverage_potential="Проверить спрос до увольнения",
                evidence="30 показов, 3 пользователя, 0 оплат",
                reason="цифры названы человеком",
            )
        ]
    )
    changes, warnings = profile_engine.apply_patch(profile, patch, now=NOW)
    assert warnings == []
    assert profile.assets_and_superpowers[0].id == "A1"
    assert profile.assets_and_superpowers[0].confidence == profile_engine.ASSET_ADD_CONFIDENCE == 0.65
    assert changes[0].layer == "assets_and_superpowers" and changes[0].kind == "added"

    changes, _ = profile_engine.apply_patch(
        profile,
        MemoryPatch(asset_ops=[AssetOp(op="reinforce", item_id="A1", evidence="3 платящих клиента", reason="новый факт")]),
        now=NOW,
    )
    assert profile.assets_and_superpowers[0].confidence == 0.7375
    assert profile.assets_and_superpowers[0].evidence == "3 платящих клиента"
    assert changes[0].kind == "reinforced"

    changes, _ = profile_engine.apply_patch(
        profile,
        MemoryPatch(
            asset_ops=[
                AssetOp(
                    op="update",
                    item_id="A1",
                    asset="Довёл прототип до 30 показов и 3 платящих клиентов",
                    reason="уточнилась формулировка",
                )
            ]
        ),
        now=NOW,
    )
    assert profile.assets_and_superpowers[0].confidence == 0.7375
    assert profile.assets_and_superpowers[0].asset.endswith("3 платящих клиентов")
    assert changes[0].kind == "updated"

    changes, _ = profile_engine.apply_patch(
        profile,
        MemoryPatch(asset_ops=[AssetOp(op="archive", item_id="A1", reason="актив больше не актуален")]),
        now=NOW,
    )
    assert profile.assets_and_superpowers == []
    assert profile.deleted_items[-1].layer == "assets_and_superpowers"
    assert changes[0].kind == "archived"


def test_sanitize_rejects_empty_compliment_and_converts_duplicate_to_reinforce():
    session = SessionFile(
        session_id="sess_asset",
        raw_query="Показал продукт 30 людям: 3 активных пользователя, 0 оплат.",
    )
    base = UserProfile(user_id="u_assets", assets_and_superpowers=[_asset()])
    patch = MemoryPatch(
        asset_ops=[
            AssetOp(
                op="add",
                category="resilience",
                asset="Очень умный и ответственный",
                leverage_potential="Может помочь в любой ситуации",
                evidence="очень умный",
                reason="мнение модели",
            ),
            AssetOp(
                op="add",
                category="traction",
                asset="Довёл прототип до 30 показов без бюджета",
                leverage_potential="Проверить спрос до увольнения",
                evidence="30 показов, 3 активных пользователя, 0 оплат",
                reason="дословные цифры из запроса",
            ),
        ]
    )
    cleaned, warnings = sanitize_patch(patch, session, base)

    assert len(cleaned.asset_ops) == 1
    assert cleaned.asset_ops[0].op == "reinforce"
    assert cleaned.asset_ops[0].item_id == "A1"
    assert any("без проверяемого факта" in warning for warning in warnings)


def test_mock_assets_are_facts_not_compliments():
    ops, _ = mock_llm._memory_assets("Показал продукт 30 людям: 3 клиента, 0 оплат.", [])
    assert ops and ops[0]["category"] == "traction"

    offer_ops, _ = mock_llm._memory_assets("Показал прототип 30 компаниям: 3 платят.", [])
    assert offer_ops and offer_ops[0]["category"] == "traction"
    assert ops and ops[0]["category"] == "traction"
    assert "30" in ops[0]["evidence"]

    skill_ops, _ = mock_llm._memory_assets("Умею проектировать ИИ-системы и веб-приложения на Python.", [])
    assert skill_ops and skill_ops[0]["category"] == "skill"

    empty_ops, _ = mock_llm._memory_assets("Я умный, ответственный и стрессоустойчивый.", [])
    assert empty_ops == []


def test_asset_crud_endpoints(client):
    created = client.post(
        "/api/profile/assets",
        json={
            "category": "skill",
            "asset": "Проектирует мульти-агентные ИИ-системы",
            "leverage_potential": "Собрать пилот без подрядчика",
            "evidence": "Две системы в проде, 4 месяца эксплуатации",
            "confidence": 0.82,
        },
    )
    assert created.status_code == 200, created.text
    body = created.json()
    assert body["item_id"] == "A1"
    assert body["layer"] == "assets_and_superpowers"
    asset = body["profile"]["assets_and_superpowers"][0]
    assert asset["source"] == "user_edited" and asset["confidence"] == 0.82

    patched = client.patch(
        "/api/profile/assets_and_superpowers/A1",
        json={"asset": "Проектирует и запускает мульти-агентные ИИ-системы", "asset_category": "resource"},
    )
    assert patched.status_code == 200, patched.text
    asset = patched.json()["profile"]["assets_and_superpowers"][0]
    assert asset["category"] == "resource"
    assert asset["asset"].startswith("Проектирует и запускает")
    assert asset["confidence"] == 0.82

    deleted = client.delete("/api/profile/assets_and_superpowers/A1")
    assert deleted.status_code == 200, deleted.text
    assert deleted.json()["profile"]["assets_and_superpowers"] == []
    assert {"layer": "assets_and_superpowers", "item_id": "A1"} in [
        {"layer": tomb["layer"], "item_id": tomb["item_id"]}
        for tomb in deleted.json()["profile"]["deleted_items"]
    ]


def test_mock_consolidation_writes_strong_side_from_facts(client):
    query = (
        "Хочу запустить продукт для автоматизации найма. Показал прототип 30 компаниям: 3 платят, "
        "0 убытка. Умею проектировать ИИ-системы на Python."
    )
    started = client.post("/api/session/start", json={"query": query}).json()
    session_id = started["session_id"]
    calibrated = client.post(
        f"/api/session/{session_id}/calibrate",
        json={"selected_chips": {}, "optional_answers": {}, "skipped": True},
    )
    assert calibrated.status_code == 200, calibrated.text
    initial = client.post(f"/api/session/{session_id}/swarm/init", json={"hypotheses_count": 6}).json()
    probe = initial["probe"]
    for _ in range(8):
        data = client.post(
            f"/api/session/{session_id}/probe",
            json={"option_ids": [probe["options"][0]["id"]], "free_text": "", "nothing_fits": False},
        ).json()
        if data["diagnosis_summary"]:
            break
        probe = data["next_probe"]
    dossier = client.post(f"/api/session/{session_id}/dossier/generate", json={})
    assert dossier.status_code == 200, dossier.text

    consolidated = client.post(f"/api/session/{session_id}/memory/consolidate", json={})
    assert consolidated.status_code == 200, consolidated.text
    body = consolidated.json()
    assets = body["profile"]["assets_and_superpowers"]
    assert assets, body["consolidation"]["note"]
    assert all(item["confidence"] == 0.65 for item in assets)
    assert {change["kind"] for change in body["consolidation"]["applied_diff"] if change["layer"] == "assets_and_superpowers"} <= {
        "added",
        "reinforced",
        "updated",
    }
    assert any("актив" in line.lower() for line in body["consolidation"]["learnings_summary"])
