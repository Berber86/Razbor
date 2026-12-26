"""Конфигурация приложения: пути, флаги, режим LLM."""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parents[2]  # …/Razbor
load_dotenv(BASE_DIR / ".env")


def _path_env(name: str, default: Path) -> Path:
    raw = os.getenv(name)
    if not raw:
        return default
    path = Path(raw).expanduser()
    return path if path.is_absolute() else (BASE_DIR / path)


DATA_DIR = _path_env("RAZBOR_DATA_DIR", BASE_DIR / "data")
PROFILE_PATH = DATA_DIR / "user_profile.json"

# Где лежат пошаговые логи сессий. На Vercel корень проекта только для чтения,
# пишем в /tmp (единственный writable-каталог функции); путь можно переопределить.
_default_sessions = DATA_DIR / "sessions"
if os.getenv("VERCEL") and not os.getenv("RAZBOR_SESSIONS_DIR"):
    _default_sessions = Path(tempfile.gettempdir()) / "razbor" / "sessions"
SESSIONS_DIR = _path_env("RAZBOR_SESSIONS_DIR", _default_sessions)
PROMPTS_DIR = BASE_DIR / "prompts"
STATIC_DIR = Path(__file__).resolve().parent / "static"  # собранный фронтенд (vite build)

AGENT1_PROMPT_FILE = PROMPTS_DIR / "context_gap_analyzer.md"
AGENT2_PROMPT_FILE = PROMPTS_DIR / "swarm_generator.md"
AGENT3_PROMPT_FILE = PROMPTS_DIR / "info_gain_selector.md"

# Итерация 3: три режима Агента 4 — синтез досье, углубление блока, разбор возражения.
AGENT4_PROMPT_FILE = PROMPTS_DIR / "tough_strategist.md"
AGENT4_DEEP_DIVE_FILE = PROMPTS_DIR / "tough_strategist_deep_dive.md"
AGENT4_CHALLENGE_FILE = PROMPTS_DIR / "tough_strategist_challenge.md"

# Итерация 2: размеры роя и границы цикла зондов.
HYPOTHESES_COUNTS: tuple[int, ...] = (8, 16, 32)
DEFAULT_HYPOTHESES_COUNT = 16


def _truthy(raw: str | None, default: bool) -> bool:
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def use_mock_llm() -> bool:
    """Читается на каждый вызов, чтобы флаг можно было менять без перезапуска кода."""
    return _truthy(os.getenv("USE_MOCK_LLM"), default=True)


def llm_timeout_seconds() -> float:
    """Таймаут одного вызова провайдера. Ниже лимита функции на Vercel (180 с), см. vercel.json."""
    return float(os.getenv("LLM_TIMEOUT_SECONDS", "170"))


def agent2_timeout_seconds() -> float:
    """Агент 2 — один тяжёлый вызов (рой из 32 гипотез), но с запасом на ретрай."""
    return float(os.getenv("LLM_AGENT2_TIMEOUT_SECONDS", "85"))


def agent3_timeout_seconds() -> float:
    """Агент 3 вызывается дважды за /probe (вердикты + следующий зонд): бюджет на каждый вызов."""
    return float(os.getenv("LLM_AGENT3_TIMEOUT_SECONDS", "70"))


def agent4_timeout_seconds() -> float:
    """Агент 4 делает один вызов на запрос: досье целиком, углубление блока или кросс-экзамен.

    Бюджет 85 с с запасом на ремонт-ретрай: два вызова по 85 с укладываются в maxDuration 180 с,
    иначе платформа убивала бы функцию раньше, чем мы успеем вернуть понятную ошибку.
    """
    return float(os.getenv("LLM_AGENT4_TIMEOUT_SECONDS", "85"))


def agent4_max_tokens() -> int:
    """Досье — самый длинный ответ: 5 блоков по 700–1400 знаков не влезают в дефолтные 4096 токенов."""
    return int(os.getenv("LLM_AGENT4_MAX_TOKENS", "8000"))


def llm_model_label() -> str:
    """Метка модели для бейджа и лога. В live-режиме реальная модель приходит из настроек браузера."""
    if use_mock_llm():
        default = "mock-analyst-v1"
    else:
        from .services import providers  # локально: без цикла на импорте

        default = providers.defaults()["model"]
    return os.getenv("LLM_MODEL", default) or default


def ensure_dirs() -> None:
    SESSIONS_DIR.mkdir(parents=True, exist_ok=True)
