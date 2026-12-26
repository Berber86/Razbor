"""Фикс 3/3: Агент 4 — анти-попугай, смена рамки и физический Feasibility Gate."""

from __future__ import annotations

from backend.app import store
from backend.app.schemas import (
    ConstraintEntry,
    DossierBlock,
    FinalContextPayload,
    StructuralAnomaly,
    SwarmHypothesis,
)
from backend.app.services import dossier_generator, dossier_plan, mock_llm, prompts
from backend.tests.conftest import CAREER_QUERY

VERDICT_TEXT = (
    "Ты застрял между двумя опциями и ждёшь, пока рынок сам подскажет верный ход. "
    "Пока ждёшь, ресурс тает, а выбор становится дороже."
)
LEVERAGE_TEXT = (
    "### Стоп-лист — что заморозить прямо сейчас\n"
    "Пока фундамент не закрыт, ходы по основному вопросу не запускаются.\n\n"
    "### Фаза 0 — Разблокировка фундамента (2–6 недель)\n"
    "Сформулируй оффер и отправь его трём адресатам.\n"
    "**Порог перехода:** три адресата ответили с датой и суммой.\n\n"
    "### Фаза 1 — Основной стратегический маневр (1–3 месяца)\n"
    "Запусти переговоры с теми, кто ответил.\n\n"
    "### Первый открывающий шаг (48 часов – 7 дней)\n"
    "Поставь разговор на конкретный день и подготовь три вопроса.\n"
    "**Критерий срыва:** разговор не назначен или ответил отказом без даты.\n"
    "**Цена бездействия:** ещё три месяца паузы."
)


def _hypothesis(
    hyp_id: str,
    slice_name: str,
    weight: float,
    status: str = "active",
    title: str | None = None,
) -> SwarmHypothesis:
    return SwarmHypothesis(
        id=hyp_id,
        slice=slice_name,
        title=title or f"Механизм {hyp_id}",
        description=f"Описание механизма {hyp_id} с деталями.",
        initial_priority=6,
        weight=weight,
        previous_weight=weight,
        status=status,
    )


def _constraint(parameter: str, parameter_id: str, answers: list[str]) -> ConstraintEntry:
    return ConstraintEntry(
        parameter=parameter,
        parameter_id=parameter_id,
        answers=answers,
        source="calibration",
    )


def _context(client, *, anomalies: list[StructuralAnomaly] | None = None) -> FinalContextPayload:
    started = client.post("/api/session/start", json={"query": CAREER_QUERY}).json()
    calibrated = client.post(
        f"/api/session/{started['session_id']}/calibrate",
        json={"selected_chips": {}, "optional_answers": {}, "skipped": True},
    ).json()
    context = FinalContextPayload.model_validate(calibrated["final_context_payload"])
    if anomalies is not None:
        context = context.model_copy(deep=True)
        context.structural_anomalies = anomalies
    return context


def _anomaly() -> StructuralAnomaly:
    return StructuralAnomaly(
        id="no_root_cause",
        anomaly="Запрос просит выбрать между двумя опциями, но не называет, откуда берётся доход.",
        why_it_matters="Без источника дохода любой выбор опции упирается в ресурс и отменяется через месяц.",
        severity="high",
        kind="missing_root",
    )


def _blocks() -> list[DossierBlock]:
    return [
        DossierBlock(id="verdict", title="Вердикт: выбор из двух опций", content=VERDICT_TEXT),
        DossierBlock(id="reality_vs_strategy", title="Реальность против стратегии", content=VERDICT_TEXT),
        DossierBlock(id="leverage_action", title="Рычаг: Стоп-лист, Фаза 0 и первый шаг", content=LEVERAGE_TEXT),
    ]


# ───────────────────── 1. план блоков: смена рамки живёт в verdict, без дубля ─────────────────────


def test_root_anomaly_no_longer_opens_separate_root_reframing(client):
    context = _context(client, anomalies=[_anomaly()])
    plan = dossier_plan.block_plan([], store.load_profile(), context)
    assert "root_reframing" not in plan
    assert "failure_modes" in plan
    assert plan.index("failure_modes") < plan.index("leverage_action")


def test_confirmed_root_still_requires_reframing_inside_verdict():
    swarm = [_hypothesis("H01", "root_reframing", 0.81, "confirmed", "Нет источника дохода")]
    assert dossier_plan.reframing_required(swarm) is True
    assert "root_reframing" not in dossier_plan.block_plan(swarm)


def test_confirmed_hidden_context_wins_over_failure_modes(client):
    context = _context(client, anomalies=[_anomaly()])
    swarm = [_hypothesis("H02", "hidden_payoff", 0.74, "confirmed")]
    plan = dossier_plan.block_plan(swarm, store.load_profile(), context)
    assert "hidden_context" in plan
    assert "failure_modes" not in plan


def test_plain_session_keeps_failure_modes(client):
    context = _context(client, anomalies=[])
    plan = dossier_plan.block_plan([], store.load_profile(), context)
    assert "reframing" not in plan
    assert "failure_modes" in plan


# ───────────────────── 2. страховка смены рамки в вердикте ─────────────────────


def test_verdict_guard_turns_facade_into_reframing(client):
    context = _context(client, anomalies=[_anomaly()])
    blocks = dossier_generator._enforce_reframing(_blocks(), context, [])
    verdict = next(block for block in blocks if block.id == "verdict")
    lowered = verdict.content.lower()
    assert "ложный фасад" in lowered
    assert "уровень выше" in lowered
    assert "доход" in lowered
    assert VERDICT_TEXT in verdict.content


def test_verdict_guard_keeps_ready_reframing(client):
    context = _context(client, anomalies=[_anomaly()])
    blocks = _blocks()
    blocks[0].content = "Ты пришёл решать выбор опции, но это ложный фасад. Реальная авария на уровень выше."
    result = dossier_generator._enforce_reframing(blocks, context, [])
    assert result[0].content == blocks[0].content


def test_verdict_guard_does_nothing_without_root(client):
    context = _context(client, anomalies=[])
    blocks = _blocks()
    result = dossier_generator._enforce_reframing(blocks, context, [])
    assert result[0].content == VERDICT_TEXT


# ───────────────────── 3. Feasibility Gate: физика, а не «посчитай дефицит» ─────────────────────


def _bankrupt_context(client) -> FinalContextPayload:
    context = _context(client, anomalies=[_anomaly()])
    context = context.model_copy(deep=True)
    context.verified_constraints = [
        _constraint("Доход", "income", ["доход = 0, не работаю"]),
        _constraint("Обязательства", "obligations", ["аренда 60 000, двое детей на мне"]),
    ]
    return context


def test_feasibility_blocker_detects_zero_income_and_obligations(client):
    blocker = dossier_plan.feasibility_blocker(_bankrupt_context(client))
    assert blocker is not None
    assert blocker["weeks"] == "6"
    assert "доход" in blocker["return_threshold"]


def test_feasibility_gate_rewrites_leverage_into_blocker_zero(client):
    context = _bankrupt_context(client)
    flat = _blocks()
    flat[2].content = (
        "**Ход 1. Закрыть одну опцию письменно.** Сформулируй оффер и отправь его трём адресатам. "
        "**Ход 2. Назначить дату.** Поставь разговор на конкретный день."
    )
    blocks = dossier_generator._enforce_feasibility(flat, context)
    leverage = next(block for block in blocks if block.id == "leverage_action")
    reality = next(block for block in blocks if block.id == "reality_vs_strategy")
    assert "Блокер 0" in leverage.content
    assert "снят с повестки" in leverage.content
    assert "Порог перехода" in leverage.content
    assert "Первый открывающий шаг" in leverage.content
    assert "Расчёт не создаёт денег" in reality.content
    assert "Ход 1. Закрыть одну опцию письменно" in leverage.content


def test_feasibility_gate_silent_when_resource_is_alive(client):
    context = _context(client, anomalies=[])
    blocks = dossier_generator._enforce_feasibility(_blocks(), context)
    assert blocks[2].content == LEVERAGE_TEXT


# ───────────────────── 4. вход Агента 4 и mock-контракт ─────────────────────


def test_agent4_prompt_carries_truth_sections_and_rules(client):
    context = _bankrupt_context(client)
    prompt = prompts.agent4_dossier_user_prompt(context, store.load_profile(), [], [], None)
    for header in (
        "VERIFIED_CONSTRAINTS",
        "SELF_REPORTED_ADMISSIONS",
        "STRUCTURAL_ANOMALIES",
        "CONFIRMED_ROOT_CAUSES",
        "ROOT_REFRAMING_REQUIRED: true",
        "FEASIBILITY GATE",
    ):
        assert header in prompt
    assert "Анти-Попугай" in prompt
    assert "Блокер 0" in prompt


def test_mock_plan_has_no_legacy_root_reframing(client):
    context = _context(client, anomalies=[_anomaly()])
    plan = mock_llm._mock_dossier_plan({}, store.load_profile().model_dump(mode="json"), context.model_dump(mode="json"))
    assert "root_reframing" not in mock_llm.KNOWN_BLOCK_IDS
    assert "root_reframing" not in plan
    assert "failure_modes" in plan
