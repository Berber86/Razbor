"""Агент «Paradox_Investigator»: раунды воронки парадоксов и короткий финальный синтез.

Контракт LLM прежний: только ``llm_client.call_structured`` с JSON Schema, поэтому
``USE_MOCK_LLM=true`` подхватывается автоматически. Модуль очищает формулировки и
нормализует раунд; рекомендованные размеры (3×5 → 2×4 → 1×3) остаются правилом промпта,
а не поводом отклонить валидный ответ модели.
"""

from __future__ import annotations

import logging
import re

from .. import config
from ..schemas import (
    PARADOX_ROUND_SIZES,
    PARADOX_ROUND_TITLES,
    FinalContextPayload,
    LLMRunInfo,
    LLMSettings,
    ParadoxFactDraft,
    ParadoxItem,
    ParadoxRound,
    ParadoxRoundDraft,
    ParadoxSynthesisDraft,
    ParadoxSynthesisResult,
    ResolvedAnomaly,
    UserProfile,
    utc_now,
)
from . import llm_client, prompts

logger = logging.getLogger("razbor.paradox")

TITLE_LIMIT = 110
QUESTION_LIMIT = 380
OPTION_LIMIT = 120
TRUTH_LIMIT = 400


class ParadoxContractError(RuntimeError):
    """Модель вернула раунд, который нельзя привести к контракту воронки."""


def _clean(text: str, limit: int) -> str:
    """Схлопывает пробелы и снимает кавычки только парой, чтобы не рвать цитату внутри фразы."""
    clean = re.sub(r"\s+", " ", str(text)).strip()
    pairs = {"«": "»", "\"": "\"", "'": "'"}
    if len(clean) >= 2 and clean[0] in pairs and clean[-1] == pairs[clean[0]]:
        clean = clean[1:-1].strip()
    return clean[:limit].strip()


def _slug(text: str, fallback: str) -> str:
    raw = re.sub(r"[^a-z0-9_]+", "_", str(text).lower()).strip("_")
    return (raw or fallback)[:48]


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


def _sanitize_round(output: ParadoxRoundDraft, round_number: int) -> ParadoxRound:
    """Приводит раунд к рабочему виду без падений на смысловых расхождениях.

    Количество парадоксов/опций, длина заголовка и вопрос — рекомендации промпта.
    Модель может прислать на один парадокс меньше или собрать варианты короче:
    раунд принимается, а расхождение остаётся только в логе.
    """
    expected_paradoxes, expected_options = PARADOX_ROUND_SIZES[round_number]
    if len(output.paradoxes) != expected_paradoxes:
        logger.warning(
            "paradox round %s: ожидалось %s парадоксов, пришло %s — принимаем как есть",
            round_number,
            expected_paradoxes,
            len(output.paradoxes),
        )

    items: list[ParadoxItem] = []
    seen_ids: set[str] = set()
    raw_paradoxes = output.paradoxes
    if len(raw_paradoxes) > 3:
        logger.warning(
            "paradox round %s: %s парадоксов не влезают в экран — показываем первые 3",
            round_number,
            len(raw_paradoxes),
        )
        raw_paradoxes = raw_paradoxes[:3]
    for index, draft in enumerate(raw_paradoxes, start=1):
        options: list[str] = []
        for raw in draft.options[:5]:
            option = _clean(raw, OPTION_LIMIT)
            if not option or option.lower() in {item.lower() for item in options}:
                continue
            if option.lower().strip(" .") in {"другое", "затрудняюсь ответить", "иное"}:
                continue
            options.append(option)
        if len(options) < expected_options:
            logger.warning(
                "paradox round %s, paradox %s: %s опций вместо рекомендованных %s",
                round_number,
                index,
                len(options),
                expected_options,
            )
        paradox_id = _slug(draft.id, f"p{round_number}_{index}")
        while paradox_id in seen_ids:
            paradox_id = f"{paradox_id}_x"
        seen_ids.add(paradox_id)
        title = _clean(draft.title, TITLE_LIMIT) or f"Парадокс {index}"
        question = _clean(draft.question, QUESTION_LIMIT) or "Что здесь на самом деле удерживает ситуацию?"
        if len(_clean(draft.title, TITLE_LIMIT)) < 3 or len(_clean(draft.question, QUESTION_LIMIT)) < 8:
            logger.warning("paradox round %s, paradox %s: короткий заголовок/вопрос — принят", round_number, index)
        items.append(
            ParadoxItem(id=paradox_id, title=title, question=question, options=options)
        )

    return ParadoxRound(
        round_number=round_number,  # type: ignore[arg-type]
        title=PARADOX_ROUND_TITLES[round_number],
        paradoxes=items,
    )


def generate_round(
    context: FinalContextPayload,
    profile: UserProfile,
    round_number: int,
    history: list[ParadoxRound],
    settings: LLMSettings | None = None,
) -> tuple[ParadoxRound, LLMRunInfo]:
    """Один раунд воронки: 3×5, 2×4 или 1×3."""
    if round_number not in PARADOX_ROUND_SIZES:
        raise ValueError(f"unknown paradox round: {round_number}")
    result = llm_client.call_structured(
        system_prompt=prompts._with_schema(
            config.PARADOX_ROUNDS_FILE.read_text(encoding="utf-8").strip(),  # type: ignore[arg-type]
            ParadoxRoundDraft.model_json_schema(),
        ),
        user_prompt=prompts.paradox_round_user_prompt(context, profile, round_number, history, utc_now()),
        json_schema=ParadoxRoundDraft.model_json_schema(),
        schema_model=ParadoxRoundDraft,
        settings=settings,
        timeout_seconds=config.agent4_timeout_seconds(),
        max_tokens=config.agent4_max_tokens(),
    )
    output = ParadoxRoundDraft.model_validate(result.data)
    if not output.paradoxes:
        # Пустой массив — структурный сбой: один повтор запрашивает раунд заново.
        logger.warning("paradox round %s: пустой массив — один повтор", round_number)
        result = llm_client.call_structured(
            system_prompt=prompts._with_schema(
                config.PARADOX_ROUNDS_FILE.read_text(encoding="utf-8").strip(),  # type: ignore[arg-type]
                ParadoxRoundDraft.model_json_schema(),
            ),
            user_prompt=prompts.paradox_round_user_prompt(context, profile, round_number, history, utc_now()),
            json_schema=ParadoxRoundDraft.model_json_schema(),
            schema_model=ParadoxRoundDraft,
            settings=settings,
            timeout_seconds=config.agent4_timeout_seconds(),
            max_tokens=config.agent4_max_tokens(),
        )
        output = ParadoxRoundDraft.model_validate(result.data)
        if not output.paradoxes:
            raise ParadoxContractError("модель вернула пустой раунд парадоксов после повтора")
    if int(output.round_number) != round_number:
        logger.warning(
            "paradox: модель вернула раунд %s, ожидался %s — номер выставляет бэкенд",
            output.round_number,
            round_number,
        )
    return _sanitize_round(output, round_number), _run_info(result)


def synthesize(
    context: FinalContextPayload,
    profile: UserProfile,
    history: list[ParadoxRound],
    skipped: bool,
    settings: LLMSettings | None = None,
) -> tuple[ParadoxSynthesisResult, LLMRunInfo]:
    """Короткий финальный синтез: вскрытые истины + новые твёрдые факты."""
    result = llm_client.call_structured(
        system_prompt=prompts._with_schema(
            config.PARADOX_SYNTHESIS_FILE.read_text(encoding="utf-8").strip(),  # type: ignore[arg-type]
            ParadoxSynthesisDraft.model_json_schema(),
        ),
        user_prompt=prompts.paradox_synthesis_user_prompt(context, profile, history, skipped, utc_now()),
        json_schema=ParadoxSynthesisDraft.model_json_schema(),
        schema_model=ParadoxSynthesisDraft,
        settings=settings,
        timeout_seconds=config.agent4_timeout_seconds(),
        max_tokens=config.agent4_max_tokens(),
    )
    output = ParadoxSynthesisDraft.model_validate(result.data)

    truths: list[str] = []
    for raw in output.synthesized_truths:
        truth = _clean(raw, TRUTH_LIMIT)
        if truth and truth not in truths:
            truths.append(truth)
    if not truths:
        logger.warning("paradox synthesis: модель не дала вскрытых объяснений — принимаем пустой список")

    facts: list[ParadoxFactDraft] = []
    for raw in output.new_verified_constraints:
        parameter = _clean(raw.parameter, 80)
        answer = _clean(raw.answer, 400)
        if len(parameter) < 2 or len(answer) < 3:
            continue
        facts.append(ParadoxFactDraft(parameter=parameter, answer=answer))

    # Разделение аномалий — часть контракта синтеза, а не свободный текст модели:
    # закрыть можно только реально существующую аномалию, id и текст берём из контекста.
    origin = {item.id: item for item in context.structural_anomalies}
    resolved: list[ResolvedAnomaly] = []
    seen_resolved: set[str] = set()
    for raw in output.resolved_anomalies:
        anomaly_id = raw.anomaly_id.strip()
        if anomaly_id not in origin or anomaly_id in seen_resolved:
            continue
        fact = _clean(raw.resolved_fact, 500)
        if len(fact) < 5:
            continue
        source = origin[anomaly_id]
        resolved.append(
            ResolvedAnomaly(
                id=source.id,
                anomaly=source.anomaly,
                resolved_fact=fact,
                severity=source.severity,
                kind=source.kind,
            )
        )
        seen_resolved.add(anomaly_id)

    new_open = []
    used_ids = set(origin) | seen_resolved
    for raw in output.new_open_anomalies:
        new_id = _slug(raw.id, f"open_{len(new_open) + 1}")[:38]
        while new_id in used_ids:
            new_id = f"{new_id[:34]}_{len(used_ids)}"
        new_open.append(
            raw.model_copy(
                update={
                    "id": new_id,
                    "anomaly": _clean(raw.anomaly, 400),
                    "why_it_matters": _clean(raw.why_it_matters, 400),
                }
            )
        )
        used_ids.add(new_id)
    return (
        ParadoxSynthesisResult(
            synthesized_truths=truths[:5],
            new_verified_constraints=facts[:4],
            resolved_anomalies=resolved[:6],
            new_open_anomalies=new_open[:3],
        ),
        _run_info(result),
    )
