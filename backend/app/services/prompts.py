"""Сборка промптов Агента 1 из markdown-файла + JSON Schema контракта."""

from __future__ import annotations

import json
from datetime import datetime

from .. import config
from ..schemas import Agent1Output, UserProfile
from ..store import profile_as_prompt_json


def agent1_system_prompt() -> str:
    if not config.AGENT1_PROMPT_FILE.exists():
        raise FileNotFoundError(f"agent prompt not found: {config.AGENT1_PROMPT_FILE}")
    base = config.AGENT1_PROMPT_FILE.read_text(encoding="utf-8").strip()
    schema = json.dumps(Agent1Output.model_json_schema(), ensure_ascii=False)
    return (
        f"{base}\n\n"
        "## JSON SCHEMA (verbatim)\n\n"
        "Ответ обязан валидироваться этой схемой. Она приоритетнее текстового описания.\n"
        f"```json\n{schema}\n```\n"
    )


def agent1_user_prompt(query: str, profile: UserProfile, today: datetime | None = None) -> str:
    today = today or datetime.now()
    safe_query = query.replace('"""', "«»").strip()
    return (
        "## ЗАПРОС ПОЛЬЗОВАТЕЛЯ\n"
        '"""\n'
        f"{safe_query}\n"
        '"""\n\n'
        "## ПРОФИЛЬ ПОЛЬЗОВАТЕЛЯ (JSON)\n"
        f"{profile_as_prompt_json(profile)}\n\n"
        "## ДАТА\n"
        f"{today.date().isoformat()}\n\n"
        "## НАПОМИНАНИЕ\n"
        "Профиль — не украшение: сверь запрос с ним до того, как формулировать пробелы. "
        "Не спрашивай того, что уже известно и актуально. Истёкшие факты помечай stale и перепроверяй. "
        "Верни только JSON по схеме."
    )
