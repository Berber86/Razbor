"""Единая абстракция над LLM: OpenAI-совместимый вызов + мок-режим.

Контракт модуля намеренно узкий:

    call_structured(system_prompt, user_prompt, json_schema, schema_model=..., settings=...) -> LLMResult

Устройство повторяет подход проектов SEXTANT/CAD:

* каталог провайдеров (`providers.py`) и OpenAI-совместимый ``/chat/completions``;
* ключ приходит из localStorage браузера вместе с запросом, серверный env-ключ —
  fallback (`HYDRA_API_KEY` / `OPENROUTER_API_KEY` / `ROUTERAI_API_KEY`);
* формат ответа запрашивается по убыванию строгости: ``json_schema`` →
  ``json_object`` → обычный текст (модели каталога не всегда принимают
  structure outputs), каждый отказ попадает в диагностику;
* ошибки провайдера переводятся в человеческий текст, ключ вырезается из всех
  сообщений (`safe_detail`), в снимок сессии попадают только провайдер/модель.

``USE_MOCK_LLM=true`` уводит весь поток в ``mock_llm`` — без сети и без ключей.
Флаг читается на каждый вызов.
"""

from __future__ import annotations

import contextvars
import json
import logging
import math
import os
import re
import time
from dataclasses import dataclass, field
from typing import Any, TypeVar

import httpx
from pydantic import BaseModel, ValidationError

from .. import config
from ..schemas import LLMSettings
from . import mock_llm, providers

logger = logging.getLogger("razbor.llm")

SchemaT = TypeVar("SchemaT", bound=BaseModel)

# Общий бюджет ожидания LLM на один HTTP-запрос. Ставится middleware в main.py,
# чтобы несколько последовательных вызовов агентов делили 170 секунд, а не
# складывались в 340 и не упирались в maxDuration функции Vercel.
_LLM_DEADLINE: contextvars.ContextVar[float | None] = contextvars.ContextVar(
    "razbor_llm_deadline", default=None
)


def start_llm_timeout_budget(seconds: float | None = None) -> contextvars.Token:
    """Открывает бюджет ожидания LLM для текущего HTTP-запроса."""
    budget = float(seconds if seconds is not None else config.llm_timeout_seconds())
    return _LLM_DEADLINE.set(time.monotonic() + max(0.0, budget))


def reset_llm_timeout_budget(token: contextvars.Token) -> None:
    _LLM_DEADLINE.reset(token)


def remaining_llm_timeout(per_call_seconds: float) -> float:
    """Сколько секунд ещё можно ждать ответ провайдера в этом запросе."""
    deadline = _LLM_DEADLINE.get()
    if deadline is None:
        return max(0.0, per_call_seconds)
    return max(0.0, min(per_call_seconds, deadline - time.monotonic()))


# Порядок деградации формата ответа: строгий Structured Outputs → json_object → plain.
RESPONSE_FORMATS = ("json_schema", "json_object", "plain")

ERROR_MESSAGES = {
    401: "Провайдер отклонил ключ или права доступа.",
    402: "Провайдер сообщил о платёжном ограничении: проверь баланс и доступ к выбранной модели.",
    403: "Провайдер отклонил ключ или права доступа.",
    404: "Провайдер не нашёл эндпоинт или модель по указанному адресу.",
    429: "Провайдер сообщил о лимите или слишком частых запросах.",
}


class LLMError(RuntimeError):
    """Базовая ошибка слоя LLM."""


class LLMContractError(LLMError):
    """Ответ модели не разобрался как JSON или не прошёл валидацию по схеме."""

    def __init__(self, message: str, raw_text: str = ""):
        super().__init__(message)
        self.raw_text = raw_text


class LLMProviderError(LLMError):
    """Провайдер ответил ошибкой, таймаутом или пустым содержимым."""

    def __init__(self, message: str, diagnostics: list[str] | None = None, status: int | None = None):
        super().__init__(message)
        self.diagnostics = diagnostics or []
        self.status = status


@dataclass(slots=True)
class RawCall:
    """Сырой ответ провайдера + техническая телеметрия вызова."""

    text: str
    provider: str
    model: str
    response_format: str = "plain"
    request_id: str | None = None
    diagnostics: list[str] = field(default_factory=list)


@dataclass(slots=True)
class LLMResult:
    data: dict[str, Any]
    mode: str  # "mock" | "live"
    model: str
    latency_ms: int
    attempts: int
    raw_text: str
    provider: str | None = None
    response_format: str | None = None
    request_id: str | None = None


# ─────────────────────────── транспорт (точка замены) ────────────────────────


def _post_json(
    url: str, headers: dict[str, str], payload: dict[str, Any], timeout: float
) -> tuple[int, dict[str, str], str]:
    """Единственное место, где выполняется сетевой запрос.

    Замени тело, если нужен другой транспорт (прокси, корпоративный шлюз, SDK).
    Контракт: вернуть (http_status, headers, body_text).
    """
    with httpx.Client(timeout=timeout) as client:
        response = client.post(url, headers=headers, json=payload)
        return response.status_code, dict(response.headers), response.text


# ──────────────────────────── безопасность ключей ────────────────────────────


def safe_detail(value: Any, api_key: str) -> str:
    """Вырезает ключ и похожие на ключи строки из любых диагностических сообщений."""
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
    if api_key:
        text = text.replace(api_key, "[ключ скрыт]")
    text = text.replace("Bearer " + api_key, "Bearer [скрыт]") if api_key else text
    text = re.sub(r"Bearer\s+[^\s\"']+", "Bearer [скрыт]", text, flags=re.IGNORECASE)
    text = re.sub(r"(?:sk-ant-|sk-or-v1-|sk-|hk-)[A-Za-z0-9_-]{12,}", "[ключ скрыт]", text)
    return re.sub(r"\s+", " ", text).strip()[:700]


# ───────────────────────────── реальный вызов ────────────────────────────────


def _response_format(label: str, json_schema: dict[str, Any]) -> dict[str, Any]:
    if label == "json_schema":
        return {
            "response_format": {
                "type": "json_schema",
                "json_schema": {"name": "agent1_output", "schema": json_schema, "strict": False},
            }
        }
    if label == "json_object":
        return {"response_format": {"type": "json_object"}}
    return {}


def _content_text(content: Any) -> str:
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts: list[str] = []
        for part in content:
            if isinstance(part, str):
                parts.append(part)
            elif isinstance(part, dict) and isinstance(part.get("text"), str):
                parts.append(part["text"])
        return "\n".join(p for p in parts if p).strip()
    return ""


def _provider_error_text(payload: dict[str, Any]) -> str:
    error = payload.get("error")
    if isinstance(error, dict) and isinstance(error.get("message"), str):
        return error["message"]
    if isinstance(error, str):
        return error
    for key in ("message", "detail", "error_description"):
        if isinstance(payload.get(key), str):
            return payload[key]
    return ""


def _call_real_llm(
    system_prompt: str,
    user_prompt: str,
    json_schema: dict[str, Any],
    settings: LLMSettings | None,
    timeout_seconds: float | None = None,
    max_tokens: int | None = None,
) -> RawCall:
    """Реальный вызов провайдера.

    Приоритет ключа: ключ из браузера (localStorage) → env-ключ сервера.
    Если в браузере ключа нет, серверный профиль фиксирован: Гидра и
    ``pro/glm-5.3-flash`` — выбор провайдера/модели в настройках в этом случае
    не применяется, чтобы серверный ключ не уходил чужому провайдеру.
    """
    requested = providers.resolve_provider(settings.provider if settings else None)
    browser_key = providers.clean_provider_key(requested.id, settings.api_key if settings else None)
    if browser_key:
        provider = requested
        model = providers.resolve_model(provider, settings.model if settings else None)
        api_key = providers.resolve_api_key(provider, browser_key)
    else:
        provider = providers.resolve_provider(providers.SERVER_FALLBACK_PROVIDER)
        model = providers.resolve_model(provider, providers.SERVER_FALLBACK_MODEL)
        api_key = providers.resolve_api_key(provider, None)

    endpoint = f"{provider.base_url.rstrip('/')}/chat/completions"
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {api_key}",
    }
    if provider.id == "openrouter":
        headers["HTTP-Referer"] = "https://github.com/Berber86/Razbor"
        headers["X-Title"] = "RAZBOR"

    system = (
        f"{system_prompt}\n\n"
        "Верни только один корректный JSON-объект без Markdown, комментариев и пояснений."
    )
    # 170 с при лимите функции 180 с: собственный таймаут должен срабатывать раньше,
    # иначе платформа убьёт запрос и пользователь получит 504 без диагностики.
    # Бюджет общий на HTTP-запрос: ремонт-ретраи и повторные вызовы агентов
    # получают только остаток, поэтому 170 секунд — это потолок ожидания LLM.
    budget_seconds = config.llm_timeout_seconds()
    timeout = remaining_llm_timeout(timeout_seconds or budget_seconds)
    if timeout < 1.0:
        diagnostics = [
            f"Провайдер: {provider.label} ({provider.id})",
            f"Модель: {model}",
            f"Endpoint: {endpoint}",
            f"Общий лимит ожидания LLM: {int(budget_seconds)} секунд",
        ]
        raise LLMProviderError(
            f"Не удалось получить ответ от {provider.label}: исчерпан общий лимит ожидания "
            f"{int(budget_seconds)} секунд.",
            diagnostics,
        )
    max_tokens = max_tokens or int(os.getenv("LLM_MAX_TOKENS", "4096"))
    temperature = float(os.getenv("LLM_TEMPERATURE", "0.45"))

    attempted: list[str] = []
    last_detail: list[str] = []
    started = time.perf_counter()

    for label in RESPONSE_FORMATS:
        payload: dict[str, Any] = {
            "model": model,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user_prompt},
            ],
            **_response_format(label, json_schema),
        }
        if provider.id == "openrouter" and label == "json_schema":
            payload["reasoning"] = {"max_tokens": 160, "exclude": True}

        attempted.append(label)
        try:
            status, response_headers, raw_body = _post_json(endpoint, headers, payload, timeout)
        except httpx.TimeoutException:
            elapsed = int((time.perf_counter() - started) * 1000)
            timeout_label = max(1, math.ceil(timeout))
            diagnostics = [
                f"Провайдер: {provider.label} ({provider.id})",
                f"Модель: {model}",
                f"Endpoint: {endpoint}",
                f"Время до ошибки: {elapsed} мс",
                f"Причина: таймаут {timeout_label} секунд",
            ]
            logger.error("[RAZBOR LLM] timeout provider=%s model=%s elapsed_ms=%s", provider.id, model, elapsed)
            raise LLMProviderError(
                f"Не удалось получить ответ от {provider.label}: таймаут {timeout_label} секунд.",
                diagnostics,
            ) from None
        except httpx.HTTPError as exc:
            diagnostics = [
                f"Провайдер: {provider.label} ({provider.id})",
                f"Модель: {model}",
                f"Endpoint: {endpoint}",
                f"Причина: ошибка сети — {safe_detail(str(exc), api_key)}",
            ]
            logger.error("[RAZBOR LLM] transport error provider=%s: %s", provider.id, exc.__class__.__name__)
            raise LLMProviderError(
                f"Не удалось соединиться с {provider.label}. Проверь сеть и адрес провайдера.",
                diagnostics,
            ) from None

        elapsed = int((time.perf_counter() - started) * 1000)
        try:
            body = json.loads(raw_body) if raw_body else {}
        except json.JSONDecodeError:
            body = {}
        if not isinstance(body, dict):
            body = {}

        request_id = (
            response_headers.get("x-request-id")
            or response_headers.get("request-id")
            or response_headers.get("x-openrouter-id")
        )

        if status == 400 and label != RESPONSE_FORMATS[-1]:
            # Модель каталога не принимает response_format/reasoning — пробуем следующий формат.
            provider_error = safe_detail(_provider_error_text(body) or f"HTTP {status}", api_key)
            last_detail = [
                f"Провайдер: {provider.label} ({provider.id})",
                f"Модель: {model}",
                f"HTTP: {status}",
                f"Ответ провайдера: {provider_error}",
            ]
            logger.warning(
                "[RAZBOR LLM] format fallback provider=%s model=%s format=%s status=400",
                provider.id, model, label,
            )
            continue

        if not 200 <= status < 300:
            provider_error = safe_detail(_provider_error_text(body) or f"HTTP {status}", api_key)
            diagnostics = [
                f"Провайдер: {provider.label} ({provider.id})",
                f"Модель: {model}",
                f"Endpoint: {endpoint}",
                f"HTTP: {status}",
                f"Время ответа: {elapsed} мс",
                f"Лимит вывода: {max_tokens} токенов",
                *( [f"Request ID: {request_id}"] if request_id else [] ),
                f"Испробованные форматы: {', '.join(attempted)}",
                f"Ответ провайдера: {provider_error or 'тело без читаемого описания ошибки'}",
            ]
            logger.error(
                "[RAZBOR LLM] provider error provider=%s model=%s status=%s elapsed_ms=%s",
                provider.id, model, status, elapsed,
            )
            message = ERROR_MESSAGES.get(
                status,
                "Провайдер не принял модель или параметры запроса." if status == 400
                else f"Провайдер вернул HTTP {status}.",
            )
            raise LLMProviderError(message, diagnostics, status=status)

        choices = body.get("choices") if isinstance(body.get("choices"), list) else []
        choice = choices[0] if choices and isinstance(choices[0], dict) else {}
        message_payload = choice.get("message") if isinstance(choice.get("message"), dict) else {}
        text = _content_text(message_payload.get("content"))

        if not text:
            finish = str(choice.get("finish_reason") or "не указан")
            usage = body.get("usage") if isinstance(body.get("usage"), dict) else {}
            refusal = message_payload.get("refusal")
            diagnostics = [
                f"Провайдер: {provider.label} ({provider.id})",
                f"Модель: {model}",
                f"HTTP: {status}",
                f"Время ответа: {elapsed} мс",
                f"Лимит вывода: {max_tokens} токенов",
                f"Ответов choices: {len(choices)}",
                f"finish_reason: {finish}",
                f"Тип message.content: {type(message_payload.get('content')).__name__}",
                *( [f"completion_tokens: {usage.get('completion_tokens')}"] if usage.get('completion_tokens') else [] ),
                *( [f"Request ID: {request_id}"] if request_id else [] ),
                *( [f"Отказ модели: {safe_detail(refusal, api_key)}"] if isinstance(refusal, str) else [] ),
            ]
            logger.error(
                "[RAZBOR LLM] empty content provider=%s model=%s finish=%s elapsed_ms=%s",
                provider.id, model, finish, elapsed,
            )
            user_message = (
                "Модель израсходовала лимит генерации на reasoning и не успела сформировать ответ. "
                "Увеличь LLM_MAX_TOKENS или выбери другую модель."
                if finish == "length"
                else "Провайдер принял запрос, но не вернул текст ответа."
            )
            raise LLMProviderError(user_message, diagnostics)

        return RawCall(
            text=text,
            provider=provider.id,
            model=model,
            response_format=label,
            request_id=request_id,
            diagnostics=last_detail,
        )

    raise LLMProviderError(
        "Провайдер отклонил все поддерживаемые форматы ответа.",
        last_detail or [f"Испробованные форматы: {', '.join(attempted)}"],
    )


# ─────────────────────────── разбор и валидация ──────────────────────────────


def _extract_json(raw_text: str) -> dict[str, Any]:
    """Достаёт JSON-объект из ответа модели: ```json-блок, чистый JSON или текст с обёрткой."""
    text = (raw_text or "").lstrip("\ufeff").strip()
    if not text:
        raise LLMContractError("empty response from LLM")

    candidates: list[str] = []
    stripped = text
    if stripped.startswith("```"):
        stripped = stripped.split("\n", 1)[1] if "\n" in stripped else stripped
        if stripped.rstrip().endswith("```"):
            stripped = stripped.rstrip()[:-3]
        candidates.append(stripped.strip())
    candidates.append(text)

    # Сбалансированный первый объект: переживает болтовню модели вокруг JSON.
    start = text.find("{")
    if start != -1:
        depth, in_string, escaped = 0, False, False
        for index in range(start, len(text)):
            char = text[index]
            if in_string:
                if escaped:
                    escaped = False
                elif char == "\\":
                    escaped = True
                elif char == '"':
                    in_string = False
                continue
            if char == '"':
                in_string = True
            elif char == "{":
                depth += 1
            elif char == "}":
                depth -= 1
                if depth == 0:
                    candidates.append(text[start : index + 1])
                    break

    for candidate in candidates:
        try:
            parsed = json.loads(candidate)
        except json.JSONDecodeError:
            continue
        for _ in range(2):  # модель иногда кладёт JSON строкой внутрь JSON
            if not isinstance(parsed, str):
                break
            try:
                parsed = json.loads(parsed)
            except json.JSONDecodeError:
                break
        if isinstance(parsed, dict):
            return parsed

    raise LLMContractError("LLM response is not a JSON object", raw_text=raw_text)


class LLMClient:
    """Режим + вызов + парсинг + валидация по схеме + один ремонт-ретрай."""

    max_attempts = 2

    def call_structured(
        self,
        system_prompt: str,
        user_prompt: str,
        json_schema: dict[str, Any],
        schema_model: type[SchemaT] | None = None,
        settings: LLMSettings | None = None,
        timeout_seconds: float | None = None,
        max_tokens: int | None = None,
    ) -> LLMResult:
        started = time.perf_counter()
        mode = "mock" if config.use_mock_llm() else "live"
        prompt = user_prompt
        last_error: Exception | None = None

        for attempt in range(1, self.max_attempts + 1):
            try:
                if mode == "mock":
                    raw = RawCall(
                        text=mock_llm.generate(system_prompt=system_prompt, user_prompt=prompt),
                        provider="mock",
                        model=config.llm_model_label(),
                        response_format="mock",
                    )
                else:
                    raw = _call_real_llm(system_prompt, prompt, json_schema, settings, timeout_seconds, max_tokens)

                payload = _extract_json(raw.text)
                data = (
                    schema_model.model_validate(payload).model_dump(mode="json")
                    if schema_model is not None
                    else payload
                )
                return LLMResult(
                    data=data,
                    mode=mode,
                    model=raw.model,
                    latency_ms=int((time.perf_counter() - started) * 1000),
                    attempts=attempt,
                    raw_text=raw.text,
                    provider=raw.provider,
                    response_format=raw.response_format,
                    request_id=raw.request_id,
                )
            except LLMProviderError:
                raise  # сеть/ключ/лимиты повторять бессмысленно
            except (LLMContractError, ValidationError) as exc:
                last_error = exc
                logger.warning("LLM contract violation on attempt %s: %s", attempt, exc)
                if mode == "mock" or attempt >= self.max_attempts:
                    break
                prompt = (
                    f"{user_prompt}\n\n## ПРЕДЫДУЩАЯ ПОПЫТКА БЫЛА ОТКЛОНЕНА\n"
                    f"Причина: {exc}\n"
                    "Верни ТОЛЬКО валидный JSON-объект строго по JSON Schema, без пояснений и markdown."
                )

        if isinstance(last_error, ValidationError):
            raise LLMContractError(
                f"LLM output does not match schema: {last_error}", raw_text=str(last_error)
            )
        raise last_error or LLMError("unknown LLM failure")


_default_client = LLMClient()


def call_structured(
    system_prompt: str,
    user_prompt: str,
    json_schema: dict[str, Any],
    schema_model: type[SchemaT] | None = None,
    settings: LLMSettings | None = None,
    timeout_seconds: float | None = None,
    max_tokens: int | None = None,
) -> LLMResult:
    return _default_client.call_structured(
        system_prompt, user_prompt, json_schema, schema_model, settings, timeout_seconds, max_tokens
    )
