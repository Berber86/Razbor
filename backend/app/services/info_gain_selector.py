"""Агент 3 — InfoGain_Selector: зонды и дискретные вердикты.

Два режима одного агента:

* ``next_probe`` — сформулировать следующий зонд, который раскалывает массу верхних гипотез;
* ``evaluate_answer`` — перевести ответ пользователя в дискретные вердикты по гипотезам.

Числа здесь не считаются: веса двигает ``weight_engine``. Модуль только чистит контракт,
подставляет фиксированные кнопки для ``direct_fork`` и отбрасывает ссылки на несуществующие id.
"""

from __future__ import annotations

import logging
import math
import re

from .. import config
from ..schemas import (
    Agent3ProbeOutput,
    Agent3VerdictsOutput,
    FinalContextPayload,
    LLMRunInfo,
    LLMSettings,
    MissRecoveryOutput,
    MutatedHypothesisDraft,
    ParadoxFunnel,
    Probe,
    ProbeAnswer,
    ProbeOption,
    ProbeStep,
    SwarmHypothesis,
    UserProfile,
    Verdict,
)
from . import llm_client, prompts, weight_engine

logger = logging.getLogger("razbor.probe")

ROOT_SLICE = "root_reframing"

# «Всё мимо» — промах карточек модели, а не сопротивление. Без развёрнутого текста
# останавливать воронку запрещено: сначала один короткий уточняющий вопрос.
MISS_EXPLANATION_MIN = 12
MISS_CLARIFY_QUESTION = "Если все варианты мимо — в чём на самом деле обрывается ситуация? Одна фраза."
MISS_CLARIFY_WHY = (
    "Карточки модели не попали в реальность. Нужен дословный факт, чтобы пересобрать рой, "
    "а не закрыть воронку ложным выводом."
)

# Зонды «здравого смысла»: инстинкт выживания выдают за психологическое открытие, IG = 0.
COMMON_SENSE_RE = re.compile(
    r"(?:нельзя|не\s+стоит|опасно|рискован|безрассудн|сначала\s+нужн|пока\s+не\s+появ|пока\s+нет)"
    r"[^.!?]{0,90}(?:денег|доход|подушк|аренд|ребён|ребен|дет|семь|иждивен|стабильн)"
    r"|(?:денег|доход|подушк|аренд|ребён|ребен|дет|семь|иждивен|стабильн)"
    r"[^.!?]{0,90}(?:нельзя|не\s+стоит|опасно|рискован|безрассудн|сначала)",
    re.IGNORECASE,
)

# Множители живут в одном месте: сравнение вердиктов и веса не должны разъезжаться.
VERDICT_WEIGHT: dict[Verdict, float] = weight_engine.VERDICT_MULTIPLIERS
SUPPORT: tuple[Verdict, ...] = ("support_soft", "support_hard")
REFUTE: tuple[Verdict, ...] = ("refute_soft", "refute_hard")

FORK_OPTIONS: tuple[tuple[str, str], ...] = (
    ("hit", "Попал в точку"),
    ("partial", "Частично"),
    ("miss", "Вообще мимо"),
)

OPTION_ID_RE = re.compile(r"[^a-z0-9_]+")

# Мутация разрешена только когда пользователь реально вбросил новый эмпирический факт,
# а не написал «не знаю» или пару слов эмоций.
MUTATION_MIN_TEXT = 15

# Минимум логически затронутых гипотез за один ответ. Модель часто ленится и двигает 1–2,
# оставляя остальные с дельтой 0.0% — воронка тогда не отсекает никого. Правило добивает
# покрытие конкурентами внутри тех же срезов: сигнал остаётся привязан к ответу.
BREADTH_MIN = 4
# При 1–2 зондах один ответ обязан накрыть широкий кусок роя: иначе 40–60% не отсеются.
BREADTH_SHARE = 0.55
FACT_MARKERS: tuple[str, ...] = (
    "показ",
    "показал",
    "юзер",
    "пользовател",
    "клиент",
    "плат",
    "продаж",
    "оплат",
    "звон",
    "отказ",
    "запуст",
    "сделал",
    "отправил",
    "написал",
    "опросил",
    "тест",
    "лендинг",
    "заявк",
    "выручк",
    "доход",
    "заработ",
    "потрат",
    "кредит",
    "долг",
    "нанял",
    "увол",
    "переезд",
    "болезн",
    "врач",
    "ребён",
    "ребен",
    "декрет",
    "развод",
    "месяц",
    "недел",
)


class Agent3ContractError(RuntimeError):
    """Зонд не удалось привести к рабочему виду."""


def _slug(raw: str, fallback: str) -> str:
    slug = OPTION_ID_RE.sub("_", raw.lower()).strip("_")[:32]
    return slug or fallback


def _active_ids(swarm: list[SwarmHypothesis]) -> list[str]:
    return [h.id for h in swarm if h.status == "active"]


def _living_ids(swarm: list[SwarmHypothesis]) -> list[str]:
    return [h.id for h in swarm if h.status != "eliminated"]


def _probe_targets(swarm: list[SwarmHypothesis]) -> list[str]:
    """Зонд наводится на зону неопределённости; если её нет — на всё живое."""
    return _active_ids(swarm) or _living_ids(swarm)


def _top_ids(swarm: list[SwarmHypothesis], limit: int) -> list[str]:
    return [h.id for h in weight_engine.sorted_by_weight(swarm)[:limit]]


def _filter_ids(ids: list[str], known: set[str]) -> list[str]:
    seen: list[str] = []
    for raw in ids:
        clean = raw.strip().upper()
        if clean in known and clean not in seen:
            seen.append(clean)
    return seen


def _linked_ids(option: ProbeOption) -> list[str]:
    """Гипотезы, которые карточка представляет. Для старых зондов — target_hypothesis_ids."""
    return option.linked_hypothesis_ids or option.target_hypothesis_ids


def _anti_facade_probe(context: FinalContextPayload, swarm: list[SwarmHypothesis], step: int) -> Probe | None:
    """Детерминированный корневой зонд: карточки про механизм аномалии.

    Срабатывает, когда модель обошла аномалии на первом-втором шаге или прислала
    зонд здравого смысла. Это не «умнее» модели — это гарантия контракта.
    """
    living = [h for h in swarm if h.status != "eliminated"]
    root = [h for h in living if h.slice == ROOT_SLICE]
    if not root and not context.structural_anomalies:
        return None
    ordered = root + [h for h in living if h not in root]
    if len(ordered) < 3:
        return None

    labels: list[str] = []
    for anomaly in context.structural_anomalies:
        text = re.sub(r"\s+", " ", anomaly.anomaly).strip()
        if len(text) >= 12 and text[:180] not in labels:
            labels.append(text[:180])
    # Если открытых аномалий меньше трёх, карточки берут заголовки живых корневых
    # гипотез — это материал модели, а не захардкоженный шаблон. Нет материала — нет зонда.
    for hypothesis in root:
        if len(labels) >= 3:
            break
        text = re.sub(r"\s+", " ", hypothesis.title).strip()
        if len(text) >= 12 and text[:180] not in labels:
            labels.append(text[:180])
    if len(labels) < 3:
        return None

    targets = ordered[:3]
    options = [
        ProbeOption(
            id=f"root_{index + 1}",
            label=labels[index][:180],
            target_hypothesis_ids=[hypothesis.id],
            linked_hypothesis_ids=[hypothesis.id],
        )
        for index, hypothesis in enumerate(targets)
    ]
    return Probe(
        step=step,
        probe_type="provocation_cards",
        question="Что из этого объясняет, почему ситуация держится именно так — без варианта «всё понемногу»?",
        why_this_split=(
            "Проверяется корень и ложный фасад: механизм аномалии важнее темы запроса. "
            "Карточки покрывают разные механизмы, поэтому ответ двигает широкий кусок роя."
        ),
        options=options,
        target_hypothesis_ids=[hypothesis.id for hypothesis in targets],
        allow_free_text=True,
    )


def _swarm_cards(swarm: list[SwarmHypothesis], step: int) -> Probe:
    """Запасной зонд из живых гипотез, когда модель дала меньше трёх карточек.

    Ничего не выдумываем: показываем формулировки самого роя. Так контракт UI
    (3 карточки) сохраняется, а смысловая придирка к ответу модели не роняет этап.
    """
    living = [h for h in swarm if h.status != "eliminated"] or swarm
    ordered = weight_engine.sorted_by_weight(living)[:4]
    options: list[ProbeOption] = []
    used: set[str] = set()
    for index, hypothesis in enumerate(ordered, start=1):
        label = re.sub(r"\s+", " ", hypothesis.title).strip()[:180] or f"Версия {hypothesis.id}"
        if label.lower() in used:
            label = f"{label} ({hypothesis.id})"[:180]
        used.add(label.lower())
        options.append(
            ProbeOption(
                id=f"card_{index}",
                label=label,
                target_hypothesis_ids=[hypothesis.id],
                linked_hypothesis_ids=[hypothesis.id],
            )
        )
    while len(options) < 3:
        # «Ни одна» не должна случайно подтверждать конкретную гипотезу:
        # у служебной карточки нет связанных target/linked id.
        options.append(
            ProbeOption(
                id=f"card_{len(options) + 1}",
                label="Ни одна версия не подходит",
                target_hypothesis_ids=[],
                linked_hypothesis_ids=[],
            )
        )
    return Probe(
        step=min(max(step, 1), 10),
        probe_type="provocation_cards",
        question="Какая из версий точнее описывает, что удерживает ситуацию?",
        why_this_split="Ответ модели не дал трёх карточек; показываем формулировки роя без потери сигнала.",
        options=options[:4],
        target_hypothesis_ids=[hid for option in options[:4] for hid in option.target_hypothesis_ids],
        allow_free_text=True,
    )


def _build_probe(
    output: Agent3ProbeOutput,
    swarm: list[SwarmHypothesis],
    step: int,
    context: FinalContextPayload | None = None,
    history: list[ProbeStep] | None = None,
) -> Probe:
    targets_ids = _probe_targets(swarm)
    known = set(targets_ids)
    if not known:
        raise Agent3ContractError("нет живых гипотез: зонд не на что наводить")

    top = _top_ids(swarm, 4)
    targets = _filter_ids(output.target_hypothesis_ids, known) or top[:3]

    if output.probe_type == "direct_fork":
        fork_targets = targets[:2] or top[:2]
        options = [
            ProbeOption(
                id=oid,
                label=label,
                target_hypothesis_ids=fork_targets,
                linked_hypothesis_ids=fork_targets,
            )
            for oid, label in FORK_OPTIONS
        ]
    else:
        options = []
        for index, option in enumerate(output.options[:4]):
            option_targets = _filter_ids(option.target_hypothesis_ids, known) or [top[index % len(top)]]
            # linked_hypothesis_ids — «кого представляет карточка»: по ним и считаются вердикты
            linked = _filter_ids(option.linked_hypothesis_ids, known) or option_targets
            label = re.sub(r"\s+", " ", option.label.strip())[:180]
            if len(label) < 3:
                continue
            options.append(
                ProbeOption(
                    id=_slug(option.id, f"card_{index + 1}"),
                    label=label,
                    target_hypothesis_ids=option_targets,
                    linked_hypothesis_ids=linked,
                )
            )
        # чистим дубли id, сохраняя порядок
        unique: dict[str, ProbeOption] = {}
        for option in options:
            unique.setdefault(option.id, option)
        options = list(unique.values())
        if len(options) < 3:
            logger.warning("agent 3: карточек %s вместо 3–4 — добираем формулировками роя", len(options))
            return _swarm_cards(swarm, step)

    covered: list[str] = []
    for option in options:
        for hid in option.target_hypothesis_ids:
            if hid not in covered:
                covered.append(hid)

    question = re.sub(r"\s+", " ", output.question.strip())[:240]
    if len(question) < 5:
        logger.warning("agent 3: вопрос зонда пустой — подставляем безопасную формулировку")
        question = "Какая из версий точнее описывает, что удерживает ситуацию?"

    if context is not None:
        root_all = {h.id for h in swarm if h.slice == ROOT_SLICE}
        root_living = {h.id for h in swarm if h.slice == ROOT_SLICE and h.status != "eliminated"}
        labels_text = " ".join(option.label for option in options)
        # анти-фасадный зонд обязателен, только если корень ещё не проверяли в предыдущих шагах
        root_checked = any(set(item.probe.target_hypothesis_ids) & root_all for item in history or [])
        violates_frame = (
            step <= 2
            and (context.structural_anomalies or root_living)
            and not root_checked
            and not (set(covered) & root_all)
        )
        smells_common_sense = bool(COMMON_SENSE_RE.search(f"{question} {labels_text}"))
        if violates_frame or smells_common_sense:
            safe = _anti_facade_probe(context, swarm, step)
            if safe is not None:
                logger.warning(
                    "agent 3 probe replaced (%s): %s",
                    "здравый смысл" if smells_common_sense else "зонд мимо корня",
                    question[:120],
                )
                return safe

    return Probe(
        step=step,
        probe_type=output.probe_type,
        question=question,
        why_this_split=re.sub(r"\s+", " ", output.why_this_split.strip())[:400],
        options=options,
        target_hypothesis_ids=covered or targets,
        allow_free_text=True,
    )


def is_miss_all(probe: Probe, answer: ProbeAnswer) -> bool:
    """Явный промах карточек: «всё мимо» без выбора либо «вообще мимо» в direct_fork."""
    if probe.probe_type == "clarify_miss":
        return False
    if answer.nothing_fits:
        return True
    if probe.probe_type == "direct_fork" and "miss" in set(answer.option_ids):
        return True
    return False


def miss_is_explained(answer: ProbeAnswer) -> bool:
    """Пояснение достаточно развёрнутое, чтобы по нему пересобрать рой."""
    return len(re.sub(r"\s+", " ", answer.free_text).strip()) >= MISS_EXPLANATION_MIN


def clarify_miss_probe(step: int, swarm: list[SwarmHypothesis]) -> Probe:
    """Один короткий открытый вопрос вместо ложной остановки воронки."""
    living = [h for h in swarm if h.status == "active"]
    return Probe(
        step=min(max(step, 1), 10),
        probe_type="clarify_miss",
        question=MISS_CLARIFY_QUESTION,
        why_this_split=MISS_CLARIFY_WHY,
        options=[
            ProbeOption(
                id="clarify_text",
                label="Напишу одной фразой, где обрывается",
                target_hypothesis_ids=[h.id for h in living[:4]],
            ),
            ProbeOption(
                id="clarify_other",
                label="Обрывается не там, где карточки",
                target_hypothesis_ids=[h.id for h in living[:4]],
            ),
            ProbeOption(
                id="clarify_unsure",
                label="Пока не могу назвать точнее",
                target_hypothesis_ids=[h.id for h in living[:4]],
            ),
        ],
        target_hypothesis_ids=[h.id for h in living],
        allow_free_text=True,
    )


def recover_from_miss(
    context: FinalContextPayload,
    profile: UserProfile | None,
    swarm: list[SwarmHypothesis],
    history: list[ProbeStep],
    probe: Probe,
    miss_text: str,
    settings: LLMSettings | None = None,
    funnel: ParadoxFunnel | None = None,
) -> tuple[list[SwarmHypothesis], MissRecoveryOutput, LLMRunInfo, list[str]]:
    """2–4 свежие гипотезы из дословного пояснения; без шаблонов и без остановки воронки."""
    result = llm_client.call_structured(
        system_prompt=prompts.agent3_system_prompt(),
        user_prompt=prompts.agent3_miss_recovery_user_prompt(
            context, profile, swarm, history, probe, miss_text, funnel
        ),
        json_schema=MissRecoveryOutput.model_json_schema(),
        schema_model=MissRecoveryOutput,
        settings=settings,
        timeout_seconds=config.agent3_timeout_seconds(),
    )
    output = MissRecoveryOutput.model_validate(result.data)
    if not output.hypotheses:
        # Пустой массив восстановления — структурный сбой: один повтор, затем мягкий выход.
        logger.warning("agent 3 recovery: пустой массив гипотез — один повтор")
        result = llm_client.call_structured(
            system_prompt=prompts.agent3_system_prompt(),
            user_prompt=prompts.agent3_miss_recovery_user_prompt(
                context, profile, swarm, history, probe, miss_text, funnel
            ),
            json_schema=MissRecoveryOutput.model_json_schema(),
            schema_model=MissRecoveryOutput,
            settings=settings,
            timeout_seconds=config.agent3_timeout_seconds(),
        )
        output = MissRecoveryOutput.model_validate(result.data)
    cleaned: list[MutatedHypothesisDraft] = []
    for index, draft in enumerate(output.hypotheses, start=1):
        title = re.sub(r"\s+", " ", draft.title.strip())[:360]
        description = re.sub(r"\s+", " ", draft.description.strip())[:600]
        if not title:
            logger.warning("agent 3 recovery: пустой заголовок гипотезы %s — принимаем с меткой", index)
            title = f"Новая версия {index}"
        if not description:
            description = title
        cleaned.append(draft.model_copy(update={"title": title, "description": description}))
    known_before = {h.id for h in swarm}
    swarm, notes = weight_engine.add_mutations(swarm, cleaned, limit=4)
    added = [h.id for h in swarm if h.id not in known_before]
    if len(added) < 2:
        logger.warning(
            "agent 3 recovery: добавлено %s свежих гипотез вместо 2–4 — принимаем как есть: %s",
            len(added),
            "; ".join(notes[:3] or ["модель повторила отброшенный контур"]),
        )
    return swarm, output, _run_info(result), notes


def next_probe(
    context: FinalContextPayload,
    swarm: list[SwarmHypothesis],
    history: list[ProbeStep],
    step: int,
    count: int,
    settings: LLMSettings | None = None,
    funnel: ParadoxFunnel | None = None,
    profile: UserProfile | None = None,
) -> tuple[Probe, LLMRunInfo]:
    min_probes, max_probes = weight_engine.probe_limits(count)
    result = llm_client.call_structured(
        system_prompt=prompts.agent3_system_prompt(),
        user_prompt=prompts.agent3_probe_user_prompt(
            context, swarm, history, step, min_probes, max_probes, funnel, profile
        ),
        json_schema=Agent3ProbeOutput.model_json_schema(),
        schema_model=Agent3ProbeOutput,
        settings=settings,
        timeout_seconds=config.agent3_timeout_seconds(),
    )
    output = Agent3ProbeOutput.model_validate(result.data)
    probe = _build_probe(output, swarm, step, context, history)
    return probe, _run_info(result)


def apply_answer_guards(
    probe: Probe,
    answer: ProbeAnswer,
    swarm: list[SwarmHypothesis],
    verdicts: dict[str, Verdict],
) -> tuple[dict[str, Verdict], list[str]]:
    """Детерминированно дочиняет вердикты модели до правил карточек и развилки.

    Модель может оставить `neutral` у карточки, которую пользователь отверг, или механически
    бустить цель при «Частично». Здесь это исправляется без доверия к LLM — сигнал воронки
    не должен зависеть от аккуратности модели.
    """
    # Подтверждённый фактор не разжаловывается невыбранной карточкой: двигаем только active.
    known = {h.id for h in swarm if h.status == "active"}
    all_ids = {h.id for h in swarm}
    # вердикты по вычеркнутым сохраняем: support реабилитирует гипотезу, refute/neutral ничего не меняют
    result: dict[str, Verdict] = {hid: v for hid, v in verdicts.items() if hid in all_ids}
    notes: list[str] = []
    selected = [option for option in probe.options if option.id in set(answer.option_ids)]
    unselected = [option for option in probe.options if option.id not in set(answer.option_ids)]
    selected_linked = {hid for option in selected for hid in _linked_ids(option) if hid in known}
    unselected_linked = {hid for option in unselected for hid in _linked_ids(option) if hid in known}
    text = answer.free_text.strip()

    if probe.probe_type == "provocation_cards":
        for hid in sorted(selected_linked):
            current = result.get(hid, "neutral")
            if current in REFUTE and text:
                continue  # текст пользователя сильнее выбранной карточки — не перебиваем
            if current not in SUPPORT:
                result[hid] = "support_soft"
                notes.append(f"{hid}: выбранная карточка → support_soft")
        for hid in sorted(unselected_linked - selected_linked):
            current = result.get(hid, "neutral")
            if current in REFUTE:
                continue
            result[hid] = "refute_soft"
            notes.append(f"{hid}: карточка не выбрана → refute_soft")

    elif probe.probe_type == "direct_fork":
        targets = {hid for hid in probe.target_hypothesis_ids if hid in known}
        chosen = {option.id for option in selected}
        if "hit" in chosen:
            for hid in sorted(targets):
                if result.get(hid, "neutral") not in SUPPORT:
                    result[hid] = "support_soft"
                    notes.append(f"{hid}: «попал в точку» → support_soft")
        elif "miss" in chosen:
            for hid in sorted(targets):
                if result.get(hid, "neutral") not in REFUTE:
                    result[hid] = "refute_soft"
                    notes.append(f"{hid}: «вообще мимо» → refute_soft")
        elif "partial" in chosen:
            for hid in sorted(targets):
                current = result.get(hid, "neutral")
                if text:
                    # «Частично» + текст: автоматический буст запрещён, цель максимум neutral
                    if current in SUPPORT:
                        result[hid] = "neutral"
                        notes.append(f"{hid}: «частично» с текстом — буст снят, neutral")
                elif current == "support_hard":
                    result[hid] = "support_soft"
                    notes.append(f"{hid}: «частично» без текста — максимум support_soft")

    notes.extend(_enforce_breadth(probe, answer, swarm, result))
    return result, notes


def _enforce_breadth(
    probe: Probe,
    answer: ProbeAnswer,
    swarm: list[SwarmHypothesis],
    result: dict[str, Verdict],
) -> list[str]:
    """Добивает покрытие до 4 гипотез, не выдумывая поддержку.

    Расширение только в сторону `refute_soft` и только внутри тех срезов, которые зонд
    реально проверял: выбранная карточка/«попал в точку» вытесняет конкурентов своего
    среза, отвергнутые карточки и «всё мимо» ослабляют версии отвергнутого механизма.
    """
    # «Всё мимо» не проверяет ни один контур: добивать refute_soft по всему рою нельзя.
    if answer.nothing_fits:
        return []
    living = [h for h in swarm if h.status == "active"]
    living_ids = {h.id for h in living}
    # Воронка уже в целевой зоне 40–60% отсечения: не раздуваем её вторым зондом.
    eliminated_share = 1 - len([h for h in swarm if h.status != "eliminated"]) / len(swarm) if swarm else 0.0
    if eliminated_share >= 0.45:
        return []
    touched = {hid for hid, verdict in result.items() if verdict != "neutral" and hid in living_ids}
    need = min(len(living), max(BREADTH_MIN, math.ceil(len(living) * BREADTH_SHARE)))
    if len(touched) >= need:
        return []

    chosen = set(answer.option_ids)
    target_ids = {hid for hid in probe.target_hypothesis_ids if hid in living_ids}
    if probe.probe_type == "provocation_cards":
        linked = [
            (option, {hid for hid in _linked_ids(option) if hid in living_ids})
            for option in probe.options
        ]
        checked = {hid for _, ids in linked for hid in ids}
        watch = checked if checked else target_ids
    elif "hit" in chosen:
        watch = target_ids
    elif answer.nothing_fits:
        watch = target_ids
    else:
        watch = set()

    watch_slices = {h.slice for h in living if h.id in watch}
    if not watch_slices:
        return []

    # Сначала конкуренты в проверенных срезах, затем смежные версии по всему рою:
    # при одном зонде именно широта создаёт видимый сдвиг и отсечение.
    candidates = [h for h in living if h.id not in touched]
    candidates.sort(key=lambda h: (h.slice not in watch_slices, h.weight))
    notes: list[str] = []
    for hypothesis in candidates:
        if len(touched) >= need:
            break
        result[hypothesis.id] = "refute_soft"
        touched.add(hypothesis.id)
        notes.append(
            f"{hypothesis.id}: широкое обновление — конкурент в срезе {hypothesis.slice} → refute_soft"
        )
    return notes


def evaluate_answer(
    context: FinalContextPayload,
    probe: Probe,
    answer: ProbeAnswer,
    swarm: list[SwarmHypothesis],
    settings: LLMSettings | None = None,
    funnel: ParadoxFunnel | None = None,
    profile: UserProfile | None = None,
) -> tuple[Agent3VerdictsOutput, LLMRunInfo, dict[str, Verdict]]:
    """Возвращает (сырой разбор, метаданные, карта вердиктов, заметки детерминированных правок)."""
    answer_payload = {
        "option_ids": answer.option_ids,
        "chosen_labels": [o.label for o in probe.options if o.id in answer.option_ids],
        "free_text": answer.free_text,
        "nothing_fits": answer.nothing_fits,
    }
    result = llm_client.call_structured(
        system_prompt=prompts.agent3_system_prompt(),
        user_prompt=prompts.agent3_verdicts_user_prompt(context, probe, answer_payload, swarm, funnel, profile),
        json_schema=Agent3VerdictsOutput.model_json_schema(),
        schema_model=Agent3VerdictsOutput,
        settings=settings,
        timeout_seconds=config.agent3_timeout_seconds(),
    )
    output = Agent3VerdictsOutput.model_validate(result.data)

    known = {h.id for h in swarm}
    verdicts: dict[str, Verdict] = {}
    for entry in output.verdicts:
        hid = entry.hypothesis_id.strip().upper()
        if hid not in known:
            continue
        # если модель дала два вердикта по одной гипотезе — оставляем самый резкий сигнал
        current = verdicts.get(hid)
        if current is None or abs(math.log(VERDICT_WEIGHT[entry.verdict])) > abs(math.log(VERDICT_WEIGHT[current])):
            verdicts[hid] = entry.verdict

    verdicts, guard_notes = apply_answer_guards(probe, answer, swarm, verdicts)
    return output, _run_info(result), verdicts, guard_notes


def mutation_allowed(answer: ProbeAnswer) -> bool:
    """Мутация роя — только под существенно новый факт в свободном тексте."""
    text = answer.free_text.strip()
    if len(text) < MUTATION_MIN_TEXT:
        return False
    lowered = text.lower()
    return bool(re.search(r"\d", text)) or any(marker in lowered for marker in FACT_MARKERS)


def apply_mutations(
    swarm: list[SwarmHypothesis],
    drafts: list[MutatedHypothesisDraft],
    answer: ProbeAnswer,
) -> tuple[list[SwarmHypothesis], list[str]]:
    """Добавляет гипотезы, рождённые новым фактом. Без факта мутация не применяется."""
    if not drafts:
        return swarm, []
    if not mutation_allowed(answer):
        return swarm, []
    cleaned: list[MutatedHypothesisDraft] = []
    for draft in drafts[: weight_engine.MUTATIONS_PER_STEP]:
        title = re.sub(r"\s+", " ", draft.title.strip())[:120]
        description = re.sub(r"\s+", " ", draft.description.strip())[:600]
        if len(title) < 6 or len(description) < 10:
            continue
        cleaned.append(draft.model_copy(update={"title": title, "description": description}))
    swarm, notes = weight_engine.add_mutations(swarm, cleaned)
    return swarm, notes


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
