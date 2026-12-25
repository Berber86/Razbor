"""Единая абстракция над LLM. Единственная точка интеграции реального провайдера.

Контракт модуля намеренно узкий:

    call_structured(system_prompt, user_prompt, json_schema) -> LLMResult

Всё, что зависит от SDK/провайдера, спрятано в ``_call_real_llm`` — это и есть
место, куда подключается рабочий вызов (см. README.md, раздел «Подключение LLM»).

Флаг ``USE_MOCK_LLM=true`` уводит весь поток в ``mock_llm`` — без сети, без ключей,
с сохранением всех файлов сессий. Флаг читается на каждый вызов.
"""

from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import dataclass
from typing import Any, TypeVar

from pydantic import BaseModel, ValidationError

from .. import config
from . import mock_llm

logger = logging.getLogger("razbor.llm")

SchemaT = TypeVar("SchemaT", bound=BaseModel)

FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL | re.IGNORECASE)


class LLMError(RuntimeError):
    """Базовая ошибка слоя LLM."""


class LLMNotConfigured(LLMError):
    """Реальный провайдер ещё не подключён, а USE_MOCK_LLM=false."""


class LLMContractError(LLMError):
    """Ответ модели не разобрался как JSON или не прошёл валидацию по схеме."""

    def __init__(self, message: str, raw_text: str = ""):
        super().__init__(message)
        self.raw_text = raw_text


@dataclass(slots=True)
class LLMResult:
    data: dict[str, Any]
    mode: str  # "mock" | "live"
    model: str
    latency_ms: int
    attempts: int
    raw_text: str


# ─────────────────────────── точка интеграции ────────────────────────────────


def _call_real_llm(system_prompt: str, user_prompt: str, json_schema: dict[str, Any]) -> str:
    """ЗАМЕНИ ТЕЛО ЭТОЙ ФУНКЦИИ своим рабочим вызовом. Верни сырой текст ответа модели.

    Ниже — рабочий набросок для любого OpenAI-совместимого эндпоинта со
    structured outputs. Он не активируется, пока USE_MOCK_LLM=false и не задан
    LLM_BASE_URL: без этого поднимается LLMNotConfigured с понятным текстом.

    import os
    import httpx

    base_url = os.getenv("LLM_BASE_URL")
    if not base_url:
        raise LLMNotConfigured("LLM_BASE_URL is not set; подключи провайдера в llm_client._call_real_llm")

    payload = {
        "model": os.getenv("LLM_MODEL", "gpt-4.1-mini"),
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        "temperature": 0.4,
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": "agent1_output", "schema": json_schema, "strict": False},
        },
    }
    with httpx.Client(timeout=float(os.getenv("LLM_TIMEOUT_SECONDS", "90"))) as client:
        response = client.post(
            f"{base_url.rstrip('/')}/chat/completions",
            headers={
                "Authorization": f"Bearer {os.getenv('LLM_API_KEY', '')}",
                "Content-Type": "application/json",
            },
            json=payload,
        )
        response.raise_for_status()
        return response.json()["choices"][0]["message"]["content"]
    """
    raise LLMNotConfigured(
        "Реальный вызов LLM не подключён. Либо выставь USE_MOCK_LLM=true, "
        "либо реализуй _call_real_llm() в backend/app/services/llm_client.py."
    )


# ──────────────────────────────── клиент ─────────────────────────────────────


def _extract_json(raw_text: str) -> dict[str, Any]:
    """Достаёт JSON-объект из ответа модели: чистый JSON, ```json-блок или текст с обёрткой."""
    text = (raw_text or "").strip()
    if not text:
        raise LLMContractError("empty response from LLM")

    candidates: list[str] = []
    fence = FENCE_RE.search(text)
    if fence:
        candidates.append(fence.group(1).strip())
    candidates.append(text)

    start, end = text.find("{"), text.rfind("}")
    if start != -1 and end > start:
        candidates.append(text[start : end + 1])

    for candidate in candidates:
        try:
            parsed = json.loads(candidate)
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict):
            return parsed

    raise LLMContractError("LLM response is not a JSON object", raw_text=raw_text)


class LLMClient:
    """Тонкая обёртка: режим + парсинг + валидация по схеме + один ремонт-ретрай."""

    max_attempts = 2

    def call_structured(
        self,
        system_prompt: str,
        user_prompt: str,
        json_schema: dict[str, Any],
        schema_model: type[SchemaT] | None = None,
    ) -> LLMResult:
        started = time.perf_counter()
        mode = "mock" if config.use_mock_llm() else "live"
        model = config.llm_model_label()

        last_error: Exception | None = None
        prompt = user_prompt

        for attempt in range(1, self.max_attempts + 1):
            try:
                if mode == "mock":
                    raw_text = mock_llm.generate(system_prompt=system_prompt, user_prompt=prompt)
                else:
                    raw_text = _call_real_llm(system_prompt, prompt, json_schema)

                payload = _extract_json(raw_text)
                data = (
                    schema_model.model_validate(payload).model_dump(mode="json")
                    if schema_model is not None
                    else payload
                )
                return LLMResult(
                    data=data,
                    mode=mode,
                    model=model,
                    latency_ms=int((time.perf_counter() - started) * 1000),
                    attempts=attempt,
                    raw_text=raw_text,
                )
            except (LLMContractError, ValidationError) as exc:
                last_error = exc
                logger.warning("LLM contract violation on attempt %s: %s", attempt, exc)
                if mode == "mock" or attempt >= self.max_attempts:
                    break
                # Ремонт-ретрай: показываем модели, где именно она сломала контракт.
                prompt = (
                    f"{user_prompt}\n\n## ПРЕДЫДУЩАЯ ПОПЫТКА БЫЛА ОТКЛОНЕНА\n"
                    f"Причина: {exc}\n"
                    "Верни ТОЛЬКО валидный JSON-объект строго по JSON Schema, без пояснений и markdown."
                )

        if isinstance(last_error, ValidationError):
            raise LLMContractError(f"LLM output does not match schema: {last_error}", raw_text=str(last_error))
        raise last_error or LLMError("unknown LLM failure")


# Удобная сигнатура модуля для вызова из агентов.
_default_client = LLMClient()


def call_structured(
    system_prompt: str,
    user_prompt: str,
    json_schema: dict[str, Any],
    schema_model: type[SchemaT] | None = None,
) -> LLMResult:
    return _default_client.call_structured(system_prompt, user_prompt, json_schema, schema_model)
