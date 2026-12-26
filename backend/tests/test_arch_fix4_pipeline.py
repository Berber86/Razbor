"""Шаг 1/3: полная память, жёсткая привязка ответов и «всё мимо» как промах модели."""

from __future__ import annotations

import json
from datetime import datetime, timezone

from backend.app import store
from backend.app.schemas import (
    BlindSpot,
    CalibrationAnswers,
    CalibrationSchema,
    ChipGroup,
    ChipOption,
    Contradiction,
    LifeNuance,
    Probe,
    ProbeOption,
    Trait,
    UserProfile,
)
from backend.app.services import context_assembler, context_gap_analyzer, prompts, swarm_generator


def _profile() -> UserProfile:
    traits = [
        Trait(id=f"T{i:02d}", label=f"Черта номер {i} с проверяемым механизмом", confidence=0.5)
        for i in range(1, 13)
    ]
    nuances = [
        LifeNuance(
            id=f"L{i:02d}",
            category="finance" if i % 2 else "relationships",
            fact=f"Факт жизни номер {i}: доход и обязательства семьи",
            expires_at=(datetime(2020, 1, 1, tzinfo=timezone.utc) if i <= 3 else None),
        )
        for i in range(1, 9)
    ]
    contradictions = [
        Contradiction(
            id=f"C{i}",
            declared=f"Декларирует вариант {i}",
            observed_pattern=f"Наблюдается паттерн {i}",
            defense_mechanism=f"Защита {i}",
        )
        for i in range(1, 7)
    ]
    blind_spots = [
        BlindSpot(id=f"B{i}", domain="работа", hypothesis=f"Латентное подозрение {i}", status="latent")
        for i in range(1, 8)
    ]
    blind_spots[0] = blind_spots[0].model_copy(update={"status": "testing"})
    blind_spots[1] = blind_spots[1].model_copy(update={"status": "confirmed"})
    return UserProfile(
        user_id="arch-fix-4",
        traits_and_cognitive=traits,
        life_nuances=nuances,
        contradictions_and_defenses=contradictions,
        blind_spots=blind_spots,
    )


def test_full_profile_serializer_keeps_every_record_and_expired_nuance():
    profile = _profile()
    payload = json.loads(store.serialize_full_profile_for_llm(profile))

    assert len(payload["traits_and_cognitive"]) == 12
    assert len(payload["life_nuances"]) == 8
    assert len(payload["contradictions_and_defenses"]) == 6
    assert len(payload["blind_spots"]) == 7
    expired = [item for item in payload["life_nuances"] if item["is_expired"]]
    assert len(expired) == 3
    assert all(item["id"] in {f"L{i:02d}" for i in range(1, 9)} for item in payload["life_nuances"])
    assert {item["status"] for item in payload["blind_spots"]} >= {"latent", "testing", "confirmed"}


def test_agent3_prompts_receive_full_profile_ids():
    from backend.tests.test_arch_fix1_root_frame import _context

    profile = _profile()
    context = _context()
    probe_prompt = prompts.agent3_probe_user_prompt(context, [], [], 1, 1, 2, None, profile)
    verdicts_prompt = prompts.agent3_verdicts_user_prompt(
        context,
        Probe(
            step=1,
            probe_type="provocation_cards",
            question="Что из этого ближе к правде?",
            options=[
                ProbeOption(id="card_1", label="Вариант один", target_hypothesis_ids=[]),
                ProbeOption(id="card_2", label="Вариант два", target_hypothesis_ids=[]),
                ProbeOption(id="card_3", label="Вариант три", target_hypothesis_ids=[]),
            ],
        ),
        {"option_ids": ["card_1"]},
        [],
        None,
        profile,
    )
    for prompt in (probe_prompt, verdicts_prompt):
        assert "T12" in prompt
        assert '"L08"' in prompt
        assert '"is_expired":true' in prompt.replace(" ", "")
        assert "C6" in prompt
        assert "B7" in prompt


def test_calibration_answers_are_bound_to_group_id_and_label_not_position():
    schema = CalibrationSchema(
        intro="Проверяем два параметра",
        chip_groups=[
            ChipGroup(
                id="housing",
                parameter="Жильё и платежи",
                why_it_matters="Определяет обязательную нагрузку",
                mode="single",
                options=[
                    ChipOption(id="rent", label="Плачу аренду"),
                    ChipOption(id="own", label="Живу без платежа"),
                ],
            ),
            ChipGroup(
                id="finance",
                parameter="Финансовая подушка",
                why_it_matters="Определяет запас хода",
                mode="single",
                options=[
                    ChipOption(id="buffer", label="Есть резерв"),
                    ChipOption(id="no_buffer", label="Резерва нет"),
                ],
            ),
            ChipGroup(
                id="employment",
                parameter="Текущая занятость",
                why_it_matters="Определяет доход",
                mode="single",
                options=[
                    ChipOption(id="employed", label="Работаю по найму"),
                    ChipOption(id="free", label="Работаю на себя"),
                ],
            ),
        ],
    )
    constraints, _, _ = context_assembler._calibration_constraints(
        schema,
        CalibrationAnswers(selected_chips={"housing": ["rent"], "finance": ["buffer"], "employment": ["free"]}),
    )
    by_id = {item.chip_group_id: item for item in constraints}
    assert by_id["housing"].answers == ["Плачу аренду"]
    assert by_id["housing"].chip_group_label == "Жильё и платежи"
    assert by_id["finance"].answers == ["Есть резерв"]
    assert by_id["employment"].answers == ["Работаю на себя"]


def test_profile_hint_does_not_attach_income_fact_to_housing_group():
    profile = UserProfile(
        user_id="hint-test",
        life_nuances=[
            LifeNuance(id="L1", category="finance", fact="Доход 80 000 в месяц, работаю в найме"),
        ],
    )
    schema = CalibrationSchema(
        intro="Проверяем жильё",
        chip_groups=[
            ChipGroup(
                id="housing",
                parameter="Жильё и платежи",
                why_it_matters="Определяет обязательную нагрузку",
                mode="single",
                options=[ChipOption(id="rent", label="Плачу аренду"), ChipOption(id="own", label="Живу без платежа")],
            ),
            ChipGroup(
                id="employment",
                parameter="Текущая занятость",
                why_it_matters="Определяет доход",
                mode="single",
                options=[ChipOption(id="employed", label="Работаю по найму"), ChipOption(id="free", label="Работаю на себя")],
            ),
            ChipGroup(
                id="energy",
                parameter="Ресурс и здоровье",
                why_it_matters="Определяет запас сил",
                mode="single",
                options=[ChipOption(id="ok", label="Сил хватает"), ChipOption(id="low", label="Сил мало")],
            ),
        ],
    )
    guarded, hints = context_gap_analyzer._guard_against_profile(schema, profile)
    housing = next(group for group in guarded.chip_groups if group.id == "housing")
    assert housing.profile_fact_id is None
    assert "Жильё и платежи" not in " ".join(hints)


def test_swarm_generator_has_no_hardcoded_fallback_hypotheses():
    assert not hasattr(swarm_generator, "_fallback_draft")
    assert not hasattr(swarm_generator, "_repair_drafts")
    assert not hasattr(swarm_generator, "ROOT_ANGLES")
    assert not hasattr(swarm_generator, "DEPTH_TEMPLATES")
    assert not hasattr(swarm_generator, "DEFAULT_ANOMALY_TEXT")
    from backend.app.services import info_gain_selector

    assert not hasattr(info_gain_selector, "ROOT_CARD_FALLBACKS")
    assert not hasattr(info_gain_selector, "RESOLVED_ROOT_CARD_FALLBACKS")




def test_is_miss_all_covers_cards_and_direct_fork():
    from backend.app.schemas import Probe, ProbeAnswer, ProbeOption
    from backend.app.services import info_gain_selector

    cards = Probe(
        step=1,
        probe_type="provocation_cards",
        question="Что из этого ближе к правде?",
        options=[
            ProbeOption(id="card_1", label="Один", target_hypothesis_ids=[]),
            ProbeOption(id="card_2", label="Два", target_hypothesis_ids=[]),
            ProbeOption(id="card_3", label="Три", target_hypothesis_ids=[]),
        ],
    )
    assert info_gain_selector.is_miss_all(cards, ProbeAnswer(nothing_fits=True)) is True
    assert info_gain_selector.is_miss_all(cards, ProbeAnswer(option_ids=["card_1"])) is False

    fork = cards.model_copy(
        update={
            "probe_type": "direct_fork",
            "options": [
                ProbeOption(id="hit", label="Попал в точку", target_hypothesis_ids=[]),
                ProbeOption(id="partial", label="Частично", target_hypothesis_ids=[]),
                ProbeOption(id="miss", label="Вообще мимо", target_hypothesis_ids=[]),
            ],
        }
    )
    assert info_gain_selector.is_miss_all(fork, ProbeAnswer(option_ids=["miss"])) is True
    assert info_gain_selector.miss_is_explained(ProbeAnswer(free_text="нет")) is False
    assert info_gain_selector.miss_is_explained(
        ProbeAnswer(free_text="Обрывается на разговоре с женой о деньгах")
    ) is True

    clarify = cards.model_copy(update={"probe_type": "clarify_miss"})
    assert info_gain_selector.is_miss_all(clarify, ProbeAnswer(free_text="где-то рядом")) is False


def test_profile_hint_attaches_income_fact_to_income_group():
    profile = UserProfile(
        user_id="hint-positive",
        life_nuances=[LifeNuance(id="L1", category="finance", fact="Доход 80 000 в месяц, работаю в найме")],
    )
    schema = CalibrationSchema(
        intro="Проверяем доход",
        chip_groups=[
            ChipGroup(
                id="income",
                parameter="Доход и обязательства",
                why_it_matters="Определяет расчёт",
                mode="single",
                options=[ChipOption(id="yes", label="Доход есть"), ChipOption(id="no", label="Дохода нет")],
            ),
            ChipGroup(
                id="housing",
                parameter="Жильё и платежи",
                why_it_matters="Определяет нагрузку",
                mode="single",
                options=[ChipOption(id="rent", label="Плачу аренду"), ChipOption(id="own", label="Живу без платежа")],
            ),
            ChipGroup(
                id="energy",
                parameter="Ресурс и здоровье",
                why_it_matters="Определяет силы",
                mode="single",
                options=[ChipOption(id="ok", label="Сил хватает"), ChipOption(id="low", label="Сил мало")],
            ),
        ],
    )
    guarded, _ = context_gap_analyzer._guard_against_profile(schema, profile)
    income = next(group for group in guarded.chip_groups if group.id == "income")
    housing = next(group for group in guarded.chip_groups if group.id == "housing")
    assert income.profile_fact_id == "L1"
    assert housing.profile_fact_id is None
