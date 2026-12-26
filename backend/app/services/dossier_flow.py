"""Оркестрация Итерации 3: досье из итогов воронки и точечные реакции на блоки.

Модуль не содержит «интеллекта»: синтез, углубление и кросс-экзамен живут в
``dossier_generator``. Здесь только связка с файлом сессии, проверки состояния
и запись лога реакций — эти логи понадобятся Агенту 5 в Итерации 4.
"""

from __future__ import annotations

from .. import store
from ..schemas import (
    DOSSIER_BLOCK_IDS,
    Dossier,
    DossierBlock,
    DossierInteraction,
    FinalContextPayload,
    LLMRunInfo,
    LLMSettings,
    SessionFile,
    UserProfile,
    utc_now,
)
from . import dossier_generator


class DossierNotReady(RuntimeError):
    """Сессия не дошла до итога диагностики: досье не из чего собирать."""


class DossierMissing(RuntimeError):
    """Досье ещё не сгенерировано."""


class DossierBlockNotFound(RuntimeError):
    """В досье нет блока с таким id."""


class DossierActionRejected(RuntimeError):
    """Действие не соответствует контракту (например, «оспорить» без текста)."""

    def __init__(self, message: str, details: list[str] | None = None):
        super().__init__(message)
        self.details = details or []


def _context(session: SessionFile) -> FinalContextPayload:
    if session.final_context_payload is None:
        raise DossierNotReady("Сначала заверши сборку контекста: без final_context_payload досье не собрать.")
    return session.final_context_payload


def _swarm_note(session: SessionFile) -> str:
    """Заметка Агента 2 из журнала: одна жёсткая строка о том, что показало разложение."""
    for event in reversed(session.events):
        if event.step == "swarm_note":
            return event.note
    return ""


def generate_dossier(
    session: SessionFile,
    profile: UserProfile,
    settings: LLMSettings | None = None,
) -> tuple[SessionFile, list[LLMRunInfo], bool]:
    """Собирает досье один раз. Повторный вызов на готовом досье не тратит LLM.

    Возвращает (сессия, метаданные вызовов, признак «взято из кэша»).
    """
    context = _context(session)
    if session.diagnosis_summary is None:
        raise DossierNotReady(
            "Досье собирается после воронки зондов: сначала заверши диагностику, затем вызывай синтез."
        )
    space = session.strategy_space
    if (
        space is not None
        and space.status in {"ready", "selected"}
        and space.routes
        and space.selected_route_id is None
    ):
        raise DossierNotReady(
            "Сначала выбери маршрут на этапе 05: /routes/select. Досье не строится до выбора."
        )
    if session.dossier is not None and session.dossier.status == "ready" and session.dossier.blocks:
        return session, [], True

    blocks, run_info, note = dossier_generator.generate(
        context,
        profile,
        session.hypotheses_swarm,
        session.probes_history,
        session.diagnosis_summary,
        _swarm_note(session),
        settings,
        funnel=session.paradox_funnel,
        strategy_space=session.strategy_space,
    )
    session.dossier = Dossier(
        status="ready",
        generated_at=utc_now(),
        strategist_note=note,
        blocks=blocks,
    )
    session.stage = "dossier_ready"
    session.updated_at = utc_now()
    store.touch(
        session,
        "dossier_generated",
        f"Агент 4 собрал досье из {len(blocks)} блоков "
        f"({run_info.mode}, {run_info.model}, {run_info.latency_ms} мс).",
    )
    if note:
        store.touch(session, "dossier_note", note[:300])
    return session, [run_info], False


def react_to_block(
    session: SessionFile,
    profile: UserProfile,
    block_id: str,
    action: str,
    user_note: str | None = None,
    settings: LLMSettings | None = None,
) -> tuple[SessionFile, DossierBlock, DossierInteraction | None, list[LLMRunInfo]]:
    """Подтверждение, углубление или оспаривание блока. Вся реакция остаётся в файле сессии."""
    if session.dossier is None or not session.dossier.blocks:
        raise DossierMissing("Досье ещё не собрано: сначала вызови /dossier/generate.")
    if block_id not in DOSSIER_BLOCK_IDS:
        raise DossierBlockNotFound(f"Неизвестный блок досье: {block_id}")
    if block_id not in {block.id for block in session.dossier.blocks}:
        # блок существует в модели, но в этой сессии его нет: срез не подтвердился Радаром
        raise DossierBlockNotFound(
            f"Блока {block_id} нет в этом досье: он не генерировался, потому что срез не подтверждён."
        )
    context = _context(session)
    block = session.dossier.block(block_id)
    note = (user_note or "").strip() or None
    runs: list[LLMRunInfo] = []
    interaction: DossierInteraction | None = None

    if action == "hit":
        block.feedback = "hit"
        store.touch(session, "dossier_feedback", f"Блок {block_id} подтверждён: «в точку».")

    elif action == "deep_dive":
        interaction, run_info = dossier_generator.deep_dive(
            block,
            context,
            profile,
            session.hypotheses_swarm,
            session.probes_history,
            session.diagnosis_summary,
            _swarm_note(session),
            settings,
            funnel=session.paradox_funnel,
            strategy_space=session.strategy_space,
        )
        # углубление не переписывает блок: разбор живёт в треде под ним
        block.interactions.append(interaction)
        runs.append(run_info)
        store.touch(
            session,
            "dossier_deep_dive",
            f"Блок {block_id} углублён: {len(interaction.strategist_reply)} знаков разбора, "
            f"{run_info.mode}/{run_info.model}, {run_info.latency_ms} мс.",
        )

    elif action == "challenge":
        if not note or len(note) < 3:
            raise DossierActionRejected(
                "Для «оспорить» нужен текст: в чём промах или возражение.",
                ["Напиши хотя бы одну фразу — иначе нечего проверять по фактам."],
            )
        block.feedback = "challenged"
        interaction, run_info = dossier_generator.challenge(
            block,
            note,
            context,
            profile,
            session.hypotheses_swarm,
            session.probes_history,
            session.diagnosis_summary,
            _swarm_note(session),
            settings,
            funnel=session.paradox_funnel,
            strategy_space=session.strategy_space,
        )
        block.interactions.append(interaction)
        if interaction.updated_content:
            block.content = interaction.updated_content
        runs.append(run_info)
        store.touch(
            session,
            "dossier_challenge",
            f"Блок {block_id} оспорен ({'сопротивление' if interaction.mode == 'resistance' else 'промах модели'}): "
            f"«{note[:200]}».",
        )
        if interaction.updated_content:
            store.touch(session, "dossier_block_updated", f"Блок {block_id} переписан по итогам кросс-экзамена.")

    else:
        raise DossierActionRejected(
            f"Неизвестное действие: {action}",
            ["Допустимо: hit, deep_dive, challenge."],
        )

    session.updated_at = utc_now()
    return session, block, interaction, runs
