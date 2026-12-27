"""Конфигурация приложения: пути, флаги, режим LLM."""

from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parents[2]  # …/Razbor
load_dotenv(BASE_DIR / ".env")


# Продуктовый режим — личная память пользователя. Демо-режим оставлен только для
# обратной совместимости API и тестов; по умолчанию он никогда не включается.
PROFILE_MODES = ("fresh", "demo")
DEFAULT_PROFILE_MODE = "fresh"

# Ни профиль, ни сессии не пишутся на сервер: память живёт в localStorage браузера,
# снимок сессии приходит с каждым запросом. /tmp и файловое хранилище не используются.
PROMPTS_DIR = BASE_DIR / "prompts"
STATIC_DIR = Path(__file__).resolve().parent / "static"  # собранный фронтенд (vite build)

AGENT1_PROMPT_FILE = PROMPTS_DIR / "context_gap_analyzer.md"
AGENT2_PROMPT_FILE = PROMPTS_DIR / "swarm_generator.md"
AGENT3_PROMPT_FILE = PROMPTS_DIR / "info_gain_selector.md"

# Шаг 2/3: Strategy_Architect — пространство решений между роем и досье.
AGENT6_PROMPT_FILE = PROMPTS_DIR / "strategy_architect.md"

# Итерация 3: три режима Агента 4 — синтез досье, углубление блока, разбор возражения.
AGENT4_PROMPT_FILE = PROMPTS_DIR / "tough_strategist.md"
AGENT4_DEEP_DIVE_FILE = PROMPTS_DIR / "tough_strategist_deep_dive.md"
AGENT4_CHALLENGE_FILE = PROMPTS_DIR / "tough_strategist_challenge.md"

# Итерация 4: Агент 5 (Memory_Consolidator) — один вызов с коротким патчем на выходе.
AGENT5_PROMPT_FILE = PROMPTS_DIR / "memory_consolidator.md"

# Этап парадоксов: генерация раундов и короткий финальный синтез.
PARADOX_ROUNDS_FILE = PROMPTS_DIR / "paradox_investigator.md"
PARADOX_SYNTHESIS_FILE = PROMPTS_DIR / "paradox_investigator_synthesis.md"

# Итерация 2: размеры роя и границы цикла зондов.
HYPOTHESES_COUNTS: tuple[int, ...] = (6, 12, 18)
DEFAULT_HYPOTHESES_COUNT = 12


def _truthy(raw: str | None, default: bool) -> bool:
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def use_mock_llm() -> bool:
    """Читается на каждый вызов, чтобы флаг можно было менять без перезапуска кода."""
    return _truthy(os.getenv("USE_MOCK_LLM"), default=True)


def llm_timeout_seconds() -> float:
    """Общий бюджет ожидания LLM на один HTTP-запрос.

    По умолчанию 170 с при лимите функции Vercel 180 с (vercel.json): собственный
    таймаут должен срабатывать раньше, чтобы пользователь получил диагностику,
    а не 504 от платформы. Несколько вызовов внутри запроса делят этот бюджет.
    """
    return float(os.getenv("LLM_TIMEOUT_SECONDS", "170"))


def _agent_timeout(env_name: str) -> float:
    """Точечный лимит агента; без override совпадает с общим бюджетом LLM."""
    raw = os.getenv(env_name, "").strip()
    return float(raw) if raw else llm_timeout_seconds()


def agent2_timeout_seconds() -> float:
    """Агент 2 — один тяжёлый вызов (рой до 18 гипотез) плюс ремонт-ретрай."""
    return _agent_timeout("LLM_AGENT2_TIMEOUT_SECONDS")


def agent6_timeout_seconds() -> float:
    """Агент 6 строит 2–3 маршрута: один вызов с тем же бюджетом."""
    return _agent_timeout("LLM_AGENT6_TIMEOUT_SECONDS")


def agent3_timeout_seconds() -> float:
    """Агент 3 вызывается дважды за /probe: бюджет на каждый вызов, общий — 170 с."""
    return _agent_timeout("LLM_AGENT3_TIMEOUT_SECONDS")


def agent4_timeout_seconds() -> float:
    """Агент 4: досье целиком, углубление блока или кросс-экзамен — до 170 с на вызов.

    Ремонт-ретрай получает только остаток общего бюджета запроса, поэтому два
    вызова не могут растянуть ожидание за пределы 170 с и maxDuration 180 с.
    """
    return _agent_timeout("LLM_AGENT4_TIMEOUT_SECONDS")


def agent4_max_tokens() -> int:
    """Досье — самый длинный ответ: 5 блоков по 700–1400 знаков не влезают в дефолтные 4096 токенов."""
    return int(os.getenv("LLM_AGENT4_MAX_TOKENS", "8000"))


def agent5_timeout_seconds() -> float:
    """Агент 5 отдаёт компактный патч: до 170 с, но не дольше общего бюджета запроса."""
    return _agent_timeout("LLM_AGENT5_TIMEOUT_SECONDS")


def agent5_max_tokens() -> int:
    """Патч памяти — это список операций, а не текст: 3000 токенов с большим запасом."""
    return int(os.getenv("LLM_AGENT5_MAX_TOKENS", "3000"))


def llm_model_label() -> str:
    """Метка модели для бейджа и лога. В live-режиме реальная модель приходит из настроек браузера."""
    if use_mock_llm():
        default = "mock-analyst-v1"
    else:
        from .services import providers  # локально: без цикла на импорте

        default = providers.defaults()["model"]
    return os.getenv("LLM_MODEL", default) or default