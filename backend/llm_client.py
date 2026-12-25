"""
llm_client — единая абстрактная точка вызова LLM.

Весь проект обращается к модели ТОЛЬКО через `call_structured(...)`.
Конкретный провайдер / SDK / ключ подключается в одном месте — `_call_real_llm`.

Флаг USE_MOCK_LLM (env) определяет поведение:
  * true  — реальный вызов не производится; доменный «мок» реализован в agent1.py,
             чтобы весь интерфейс и сохранение сессий работали локально без ключей.
  * false — вызывается `_call_real_llm`.

Чтобы подключить свою реальную модель, достаточно переписать тело `_call_real_llm`
(или заменить его на вызов вашего SDK). Сигнатура `call_structured` не меняется,
поэтому ничего больше в коде править не нужно.
"""

import json
import logging
import os
from typing import Any, Dict

logger = logging.getLogger("razbor.llm")

USE_MOCK_LLM = os.getenv("USE_MOCK_LLM", "true").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)


def call_structured(
    system_prompt: str,
    user_prompt: str,
    json_schema: Dict[str, Any],
) -> Dict[str, Any]:
    """
    Возвращает dict, валидный относительно `json_schema`.

    При USE_MOCK_LLM=True вызов отсутствует — доменная логика мока живёт в agent1.py.
    Здесь оставлена только реальная транспортная ветка.
    """
    if USE_MOCK_LLM:
        raise RuntimeError(
            "USE_MOCK_LLM=true: реальный вызов LLM пропущен. "
            "Доменный мок обрабатывается в слое agent1.py."
        )
    return _call_real_llm(system_prompt, user_prompt, json_schema)


def _call_real_llm(
    system_prompt: str,
    user_prompt: str,
    json_schema: Dict[str, Any],
) -> Dict[str, Any]:
    """
    ИНТЕГРАЦИОННАЯ ТОЧКА.

    По умолчанию реализован вызов OpenAI-совместимого Chat Completions endpoint
    с JSON Schema response_format. Если ваш провайдер отличается — замените тело
    этой функции на вызов вашего SDK, сохранив сигнатуру.

    Переменные окружения (настройте под себя):
      LLM_API_KEY   — ключ доступа
      LLM_BASE_URL  — базовый URL (например https://api.openai.com/v1 или ваш прокси)
      LLM_MODEL     — имя модели
    """
    import requests  # ленивый импорт: не тянем зависимость, пока не нужно

    api_key = os.getenv("LLM_API_KEY")
    base_url = os.getenv("LLM_BASE_URL", "https://api.openai.com/v1").rstrip("/")
    model = os.getenv("LLM_MODEL", "gpt-4o-mini")

    if not api_key:
        raise RuntimeError(
            "USE_MOCK_LLM=false, но не задан LLM_API_KEY. "
            "Либо включите мок (USE_MOCK_LLM=true), либо настройте переменные LLM_*."
        )

    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        "response_format": {
            "type": "json_schema",
            "json_schema": {
                "name": "structured_output",
                "strict": True,
                "schema": json_schema,
            },
        },
        "temperature": 0.4,
    }

    logger.info("LLM request -> %s (model=%s)", base_url, model)
    resp = requests.post(
        f"{base_url}/chat/completions",
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        json=payload,
        timeout=90,
    )
    resp.raise_for_status()
    content = resp.json()["choices"][0]["message"]["content"]
    return json.loads(content)
