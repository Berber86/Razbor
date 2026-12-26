"""Агент 4 — Tough_Strategist: стратегическое досье, углубление блока, кросс-экзамен.

Модуль отвечает за контракт с моделью, а не за «творчество»: собирает промпт, вызывает
``llm_client.call_structured`` (тот же путь, что у Агентов 1–3, mock-режим подхватывается сам),
чистит разметку и приводит блоки к плану сессии. Смысловые маркеры и длина блоков —
soft warnings; отсутствие всех блоков остаётся структурной ошибкой.

Никакой арифметики здесь нет: веса и воронка остались в Итерации 2. Досье — только чтение
результатов роя, зондов и профиля.
"""

from __future__ import annotations

import logging
import re

from .. import config
from ..schemas import (
    DOSSIER_BLOCK_TITLES,
    Agent4CrossExamOutput,
    Agent4DeepDiveOutput,
    Agent4DossierOutput,
    DiagnosisSummary,
    DossierBlock,
    DossierInteraction,
    FinalContextPayload,
    LLMRunInfo,
    LLMSettings,
    ParadoxFunnel,
    ProbeStep,
    StrategySpace,
    SwarmHypothesis,
    UserProfile,
    utc_now,
)
from . import dossier_plan, llm_client, prompts

logger = logging.getLogger("razbor.dossier")

CONTENT_LIMIT = 4000
REPLY_LIMIT = 4000
TITLE_LIMIT = 120

# Маркеры, по которым видно, что модель уже сдвинула рамку или учла физику ограничений.
REFRAMING_MARKERS = (
    "ложный фасад",
    "ложн",
    "смен рамк",
    "на уровень выше",
    "выше по течению",
    "не ту поломку",
    "настоящий узел",
)
FEASIBILITY_MARKERS = ("блокер 0", "условие допуска", "снят с повестки", "неисполним", "физическ")
ROADMAP_MARKERS = ("стоп-лист", "фаза 0", "порог перехода", "фаза 1")
PHYSICS_MARKERS = ("не создаёт денег", "не создает денег", "физическ", "блокер")


class Agent4ContractError(RuntimeError):
    """Модель вернула досье или разбор, который нельзя привести к контракту."""


def _model_for(plan: list[str]) -> type[Agent4DossierOutput]:
    """Схема ответа Агента 4 без смыслового валидатора набора блоков.

    План остаётся подсказкой промпта. Лишние блоки игнорируются, недостающие
    пропускаются с предупреждением в логе, а не превращаются в ретрай/502.
    """
    _ = plan
    return Agent4DossierOutput


def _clean_text(raw: str, limit: int) -> str:
    text = raw.replace("\r\n", "\n").strip()
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text[:limit].strip()


def _clean_title(raw: str, fallback: str) -> str:
    title = re.sub(r"\s+", " ", raw.strip()).strip(" -—–:;,.!*#`")
    if not title:
        return fallback
    return title[:TITLE_LIMIT]


def _clean_refs(raw: list[str]) -> list[str]:
    refs: list[str] = []
    for item in raw:
        ref = re.sub(r"\s+", " ", str(item).strip()).strip("`.,;")
        if not ref or len(ref) > 90:
            continue
        if ref.lower() not in {r.lower() for r in refs}:
            refs.append(ref)
    return refs[:8]


LEVERAGE_STEP_RE = re.compile(r"ход\s*[12]", re.IGNORECASE)
# Четыре секции дорожной карты: Стоп-лист → Фаза 0 → Фаза 1 → первый шаг.
# Ищем именно заголовки секций (### / ** в начале строки), а не упоминания внутри текста:
# цитата условия маршрута может содержать слова «критерий провала» раньше порога.
_SECTION_PREFIX = r"(?im)^[ \t]*(?:#{1,6}[ \t]*|\*\*[ \t]*)?"
LEVERAGE_REQUIRED = (
    ("Стоп-лист", re.compile(_SECTION_PREFIX + r"стоп[\s-]*лист")),
    ("Фаза 0", re.compile(_SECTION_PREFIX + r"фаза\s*0")),
    ("Порог перехода", re.compile(_SECTION_PREFIX + r"порог\w*\s+перехода")),
    ("Фаза 1", re.compile(_SECTION_PREFIX + r"фаза\s*1")),
    (
        "Первый открывающий шаг",
        re.compile(_SECTION_PREFIX + r"(?:перв\w+\s+открывающ\w*\s+шаг|первый\s+шаг)"),
    ),
    ("Критерий срыва", re.compile(_SECTION_PREFIX + r"критери\w*\s+(?:срыва|провала)")),
    ("Цена бездействия", re.compile(_SECTION_PREFIX + r"цена\s+бездействия")),
)


def _validate_leverage(title: str, content: str) -> list[str]:
    """Возвращает замечания к дорожной карте, никогда не отменяя готовый блок.

    Маркеры «Стоп-лист → Фаза 0 → Порог → Фаза 1 → первый шаг» — правило промпта.
    Если модель их пропустила, блок сохраняется как есть; замечание уходит в лог
    (и может быть показано в warnings вызывающего кода).
    """
    issues: list[str] = []
    promised = {
        match.lower().replace(" ", ""): re.sub(r"\s+", " ", match).title()
        for match in LEVERAGE_STEP_RE.findall(title)
    }
    flat_content = content.lower().replace(" ", "")
    for step, label in sorted(promised.items()):
        if step not in flat_content:
            issues.append(f"заголовок рычага обещает «{label}», но в content его нет")
    positions: list[tuple[int, str]] = []
    for label, pattern in LEVERAGE_REQUIRED:
        match = pattern.search(content)
        if match is None:
            issues.append(f"в leverage_action нет обязательной части «{label}»")
        else:
            positions.append((match.start(), label))
    ordered = [label for _, label in sorted(positions)]
    expected = [label for label, _ in LEVERAGE_REQUIRED]
    if len(positions) == len(LEVERAGE_REQUIRED) and ordered != expected:
        issues.append(
            "в leverage_action нарушен порядок секций: нужно "
            + " → ".join(expected)
            + ", пришло "
            + " → ".join(ordered)
        )
    return issues


def _to_blocks(
    output: Agent4DossierOutput,
    plan: list[str],
    context: FinalContextPayload,
    profile: UserProfile,
    swarm: list[SwarmHypothesis],
    history: list[ProbeStep],
) -> list[DossierBlock]:
    """Приводит блоки к плану сессии, подставляет заголовки и переводит ссылки в человеческие ярлыки."""
    by_id = {block.id: block for block in output.blocks}
    fallback_refs = dossier_plan.fallback_evidence_refs(swarm, history)
    blocks: list[DossierBlock] = []
    for block_id in plan:
        source = by_id.get(block_id)
        if source is None:
            logger.warning("agent 4: в ответе нет блока %s — пропускаем без падения", block_id)
            continue
        content = _clean_text(source.content, CONTENT_LIMIT)
        if len(content) < 120:
            logger.warning("agent 4: блок %s короткий (%s знаков) — принимаем как есть", block_id, len(content))
        if not content:
            content = "Модель не раскрыла этот блок. Факты сессии остаются в силе; задай уточняющий вопрос."
        if block_id == "leverage_action":
            for issue in _validate_leverage(source.title, content):
                logger.warning("agent 4 leverage soft issue: %s", issue)
        refs = dossier_plan.humanize_evidence_refs(
            _clean_refs(source.evidence_refs), context, profile, swarm, history
        )
        blocks.append(
            DossierBlock(
                id=block_id,  # type: ignore[arg-type]
                title=_clean_title(source.title, DOSSIER_BLOCK_TITLES[block_id]),
                content=content,
                # пустой список тегов ломал бы контракт: подставляем проверяемый человеческий ярлык
                evidence_refs=refs or fallback_refs,
                feedback=None,
                interactions=[],
            )
        )
    return blocks


def _topic(context: FinalContextPayload) -> str:
    """Короткая тема исходного запроса — то, что может оказаться фасадом."""
    first = re.split(r"(?<=[.!?])\s+", (context.situation_framing or "").strip())[0]
    clean = re.sub(r"\s+", " ", first).strip(" .;:—-")
    return (clean[:120].rstrip(" ,;:—-")) or "исходная задача"


def _enforce_reframing(
    blocks: list[DossierBlock],
    context: FinalContextPayload,
    swarm: list[SwarmHypothesis],
) -> list[DossierBlock]:
    """Гарантия правила «смена рамки»: вердикт не может крутиться вокруг фасада.

    Модель может проигнорировать корень, поэтому ключевой абзац подставляется
    детерминированно — из структурной аномалии или подтверждённого корневого фактора.
    """
    if not dossier_plan.reframing_required(swarm, context):
        return blocks
    verdict = next((block for block in blocks if block.id == "verdict"), None)
    if verdict is None:
        return blocks
    lowered = verdict.content.lower()
    if any(marker in lowered for marker in REFRAMING_MARKERS):
        return blocks

    anomaly = dossier_plan.root_anomaly(context)
    root = (dossier_plan.root_causes(swarm) or [None])[0]
    if anomaly is not None:
        target = anomaly.anomaly.rstrip(". ")
        why = anomaly.why_it_matters.rstrip(". ")
    elif root is not None:
        target = f"«{root.title}»"
        why = re.split(r"(?<=[.!?])\s+", root.description)[0].rstrip(". ") or root.description
    else:
        return blocks

    paragraph = (
        f"**Ты пришёл решать задачу «{_topic(context)}», но это ложный фасад.** "
        f"Реальная авария находится на уровень выше: {target}. {why}. "
        f"Пока этот узел не решён, разговор про исходный вопрос бессмыслен."
    )
    verdict.content = (paragraph + "\n\n" + verdict.content)[:6000]
    return blocks


def _enforce_feasibility(blocks: list[DossierBlock], context: FinalContextPayload) -> list[DossierBlock]:
    """Физический Feasibility Gate: расчёт не создаёт денег, основной шаг снимается с повестки."""
    blocker = dossier_plan.feasibility_blocker(context)
    if blocker is None:
        return blocks
    topic = _topic(context)

    reality = next((block for block in blocks if block.id == "reality_vs_strategy"), None)
    if reality is not None and not any(marker in reality.content.lower() for marker in PHYSICS_MARKERS):
        physics = (
            f"**Расчёт не создаёт денег.** {blocker['blocker']} — при таком ресурсе любой подсчёт дефицита "
            "даст нехватку; бумажная математика не снимает физический блокер."
        )
        reality.content = (physics + "\n\n" + reality.content)[:6000]

    leverage = next((block for block in blocks if block.id == "leverage_action"), None)
    if leverage is not None:
        lowered = leverage.content.lower()
        has_roadmap = all(marker in lowered for marker in ROADMAP_MARKERS)
        has_gate = any(marker in lowered for marker in FEASIBILITY_MARKERS)
        if not (has_roadmap and has_gate):
            stop_list = (
                "### Стоп-лист — что заморозить прямо сейчас\n"
                f"Основной вопрос «{topic}» снят с повестки на {blocker['weeks']} недель: пока не снят "
                f"Блокер 0 ({blocker['blocker']}), любые ходы по нему физически неисполнимы и только "
                "сжигают ресурс."
            )
            phase_zero = (
                f"### Фаза 0 — Разблокировка фундамента (2–6 недель)\n"
                f"Работа идёт только с блокером: {blocker['blocker']}. Один разговор о доходе с конкретной "
                "суммой и датой, одна заявка или оффер, один отказ от расходной опции — с числом к дедлайну.\n"
                f"**Порог перехода:** основной вопрос возвращается, {blocker['return_threshold']}."
            )
            phase_one = (
                "### Фаза 1 — Основной стратегический маневр (1–3 месяца)\n"
                "После закрытия порога открывается исходная задача; ниже — ходы, которые запускаются только "
                "в этот момент."
            )
            first_step = (
                "### Первый открывающий шаг (48 часов – 7 дней)\n"
                "Выбери один разговор о доходе с конкретной суммой и датой ответа и зафиксируй его в календаре.\n"
                "**Критерий срыва:** разговор не состоялся, сумма и дата не названы или прозвучало «позже».\n"
                "**Цена бездействия:** через 3–6 месяцев тот же нулевой доход при тех же обязательствах съест "
                "остатки запаса, и выход придётся покупать уже из долговой ямы."
            )
            leverage.content = (
                stop_list
                + "\n\n"
                + phase_zero
                + "\n\n"
                + phase_one
                + "\n\n"
                + leverage.content
                + "\n\n"
                + first_step
            )[:6000]
    return blocks


def _run_info(result) -> LLMRunInfo:
    return LLMRunInfo(
        mode=result.mode,
        provider=result.provider,
        model=result.model,
        latency_ms=max(result.latency_ms, 1),
        attempts=result.attempts,
        response_format=result.response_format,
        request_id=result.request_id,
    )


def generate(
    context: FinalContextPayload,
    profile: UserProfile,
    swarm: list[SwarmHypothesis],
    history: list[ProbeStep],
    diagnosis: DiagnosisSummary | None,
    swarm_note: str = "",
    settings: LLMSettings | None = None,
    funnel: ParadoxFunnel | None = None,
    strategy_space: StrategySpace | None = None,
) -> tuple[list[DossierBlock], LLMRunInfo, str]:
    """Собирает досье по плану блоков (3–5). Возвращает (блоки, метаданные вызова, заметку стратега)."""
    plan = dossier_plan.block_plan(swarm, profile, context, strategy_space)
    model = _model_for(plan)
    result = llm_client.call_structured(
        system_prompt=prompts.agent4_system_prompt("dossier"),
        user_prompt=prompts.agent4_dossier_user_prompt(
            context,
            profile,
            swarm,
            history,
            diagnosis,
            swarm_note,
            funnel,
            strategy_space=strategy_space,
        ),
        json_schema=model.model_json_schema(),
        schema_model=model,
        settings=settings,
        timeout_seconds=config.agent4_timeout_seconds(),
        max_tokens=config.agent4_max_tokens(),
    )
    output = Agent4DossierOutput.model_validate(result.data)
    if not output.blocks:
        # Пустой массив блоков — структурный сбой, единственный повод для ретрая.
        logger.warning("agent 4: пустой массив блоков — один повтор")
        result = llm_client.call_structured(
            system_prompt=prompts.agent4_system_prompt("dossier"),
            user_prompt=prompts.agent4_dossier_user_prompt(
                context,
                profile,
                swarm,
                history,
                diagnosis,
                swarm_note,
                funnel,
                strategy_space=strategy_space,
            ),
            json_schema=model.model_json_schema(),
            schema_model=model,
            settings=settings,
            timeout_seconds=config.agent4_timeout_seconds(),
            max_tokens=config.agent4_max_tokens(),
        )
        output = Agent4DossierOutput.model_validate(result.data)
        if not output.blocks:
            raise Agent4ContractError("Tough_Strategist вернул пустой массив блоков после повтора")
    blocks = _to_blocks(output, plan, context, profile, swarm, history)
    if not blocks:
        raise Agent4ContractError("в ответе нет ни одного блока из плана досье")
    blocks = _enforce_reframing(blocks, context, swarm)
    blocks = _enforce_feasibility(blocks, context)
    note = re.sub(r"\s+", " ", output.strategist_note.strip())[:300]
    return blocks, _run_info(result), note


def deep_dive(
    block: DossierBlock,
    context: FinalContextPayload,
    profile: UserProfile,
    swarm: list[SwarmHypothesis],
    history: list[ProbeStep],
    diagnosis: DiagnosisSummary | None,
    swarm_note: str = "",
    settings: LLMSettings | None = None,
    funnel: ParadoxFunnel | None = None,
    strategy_space: StrategySpace | None = None,
) -> tuple[DossierInteraction, LLMRunInfo]:
    """Режим углубления: разворачивает один блок, текст блока не переписывает."""
    result = llm_client.call_structured(
        system_prompt=prompts.agent4_system_prompt("deep_dive"),
        user_prompt=prompts.agent4_deep_dive_user_prompt(
            block,
            context,
            profile,
            swarm,
            history,
            diagnosis,
            swarm_note,
            funnel,
            strategy_space=strategy_space,
        ),
        json_schema=Agent4DeepDiveOutput.model_json_schema(),
        schema_model=Agent4DeepDiveOutput,
        settings=settings,
        timeout_seconds=config.agent4_timeout_seconds(),
        max_tokens=config.agent4_max_tokens(),
    )
    output = Agent4DeepDiveOutput.model_validate(result.data)
    reply = _clean_text(output.strategist_reply, REPLY_LIMIT)
    if len(reply) < 120:
        logger.warning("agent 4: короткое углубление (%s знаков) — принимаем как есть", len(reply))
    if not reply:
        reply = "Стратег не дал развёрнутого разбора. Блок остался без изменений."
    updated = _clean_text(output.updated_content, CONTENT_LIMIT) if output.updated_content else None
    if updated is not None and len(updated) < 120:
        updated = None
    interaction = DossierInteraction(
        type="deep_dive",
        user_note=None,
        strategist_reply=reply,
        updated_content=updated,
        mode=None,
        timestamp=utc_now(),
    )
    return interaction, _run_info(result)


def challenge(
    block: DossierBlock,
    user_note: str,
    context: FinalContextPayload,
    profile: UserProfile,
    swarm: list[SwarmHypothesis],
    history: list[ProbeStep],
    diagnosis: DiagnosisSummary | None,
    swarm_note: str = "",
    settings: LLMSettings | None = None,
    funnel: ParadoxFunnel | None = None,
    strategy_space: StrategySpace | None = None,
) -> tuple[DossierInteraction, LLMRunInfo]:
    """Cross-Examination: сопротивление или промах модели, без автоматического согласия."""
    note = user_note.strip()
    result = llm_client.call_structured(
        system_prompt=prompts.agent4_system_prompt("challenge"),
        user_prompt=prompts.agent4_challenge_user_prompt(
            block,
            note,
            context,
            profile,
            swarm,
            history,
            diagnosis,
            swarm_note,
            funnel,
            strategy_space=strategy_space,
        ),
        json_schema=Agent4CrossExamOutput.model_json_schema(),
        schema_model=Agent4CrossExamOutput,
        settings=settings,
        timeout_seconds=config.agent4_timeout_seconds(),
        max_tokens=config.agent4_max_tokens(),
    )
    output = Agent4CrossExamOutput.model_validate(result.data)
    reply = _clean_text(output.strategist_reply, REPLY_LIMIT)
    if len(reply) < 120:
        logger.warning("agent 4: короткий разбор возражения (%s знаков) — принимаем как есть", len(reply))
    if not reply:
        reply = "Стратег не дал развёрнутого разбора возражения."

    updated = _clean_text(output.updated_content, CONTENT_LIMIT) if output.updated_content else None
    if output.verdict == "model_miss":
        if updated is None or len(updated) < 120:
            logger.warning("agent 4: model_miss без полной новой редакции — оставляем блок без изменений")
            updated = None
    else:
        # сопротивление не переписывает блок: позиция не меняется
        updated = None

    interaction = DossierInteraction(
        type="challenge",
        user_note=note,
        strategist_reply=reply,
        updated_content=updated,
        mode=output.verdict,
        timestamp=utc_now(),
    )
    return interaction, _run_info(result)
