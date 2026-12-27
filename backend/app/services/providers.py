"""Каталог LLM-провайдеров и разрешение ключа.

Повторяет конвенции проектов Berber86/CAD (`PROVIDERS_CATALOG`, `clean_provider_key`,
`resolve_api_target`) и Berber86/SEXTANT (`PROVIDERS`, ключ из localStorage → body
запроса): OpenAI-совместимые base URL, env-ключи как серверный fallback, чистка
суффикса ``$$`` у Hydra, никаких ключей в логах и файлах сессий.

Каталог — единственный источник правды: фронтенд получает его через
``GET /api/llm/providers`` и держит только офлайн-зеркало для первого рендера.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass

MODEL_RE = re.compile(r"^[\w./:-]+$")
MAX_MODEL_LENGTH = 120
MAX_KEY_LENGTH = 4096


class ProviderConfigError(ValueError):
    """Провайдер/модель/ключ не годятся для вызова. Базовая ошибка конфигурации."""

    diagnostics: list[str] = []


class UnknownProvider(ProviderConfigError):
    pass


class InvalidModel(ProviderConfigError):
    pass


class MissingApiKey(ProviderConfigError):
    def __init__(self, provider: "ProviderSpec"):
        super().__init__(
            f"Для {provider.label} нужен API-ключ. Сохрани его в настройках LLM в шапке "
            f"(localStorage браузера) или задай {provider.env_key} в env на сервере (Vercel)."
        )
        self.diagnostics = [
            f"Провайдер: {provider.label} ({provider.id})",
            f"Ожидаемый env-ключ: {provider.env_key}",
            "Ключ не найден ни в localStorage/запросе, ни в env сервера.",
        ]


@dataclass(frozen=True)
class ProviderSpec:
    id: str
    label: str
    base_url: str
    default_model: str
    env_key: str
    models: tuple[str, ...] = ()

    def public(self) -> dict:
        return {
            "id": self.id,
            "label": self.label,
            "base_url": self.base_url,
            "default_model": self.default_model,
            "env_key": self.env_key,
            "models": list(self.models),
            "env_key_configured": bool(os.getenv(self.env_key, "").strip()),
        }


# Модели синхронизированы с актуальным каталогом CAD (llm_parser.PROVIDERS_CATALOG);
# ручной ввод тоже разрешён.
PROVIDERS: dict[str, ProviderSpec] = {
    "hydra": ProviderSpec(
        id="hydra",
        label="Hydra AI",
        base_url="https://api.hydraai.ru/v1",
        default_model="pro/glm-5.3-flash",
        env_key="HYDRA_API_KEY",
        models=(
            "grok-4.7", "gpt-6-luna", "claude-haiku-5.5",
            "minimax-m3.1-flash", "pro/glm-5.3-flash", "gpt-5.6-luna",
            "pro/deepseek-v4.1-flash-1017", "gpt-5.4-nano", "cheap/gpt-6.1-terra",
            "gemini-3.1-flash-lite", "gpt-5-mini", "gemini-3.5-flash-lite",
            "cheap/gpt-6.1-sol", "gemini-3-flash", "gemini-3.8-flash",
            "gpt-5.4-mini", "gpt-6.1-terra", "gpt-5.1",
            "gpt-6-sol", "gpt-6.1-sol", "gpt-6.2-sol",
            "claude-sonnet-5", "claude-sonnet-5.5", "gemini-3.1-pro",
            "gpt-5.6-terra", "gpt-5.2", "gpt-5.3-codex",
            "gpt-5.4", "claude-opus-5.5", "gpt-5.5",
            "gpt-5.6-sol", "gpt-6.2-astra", "gpt-6-astra",
        ),
    ),
    "openrouter": ProviderSpec(
        id="openrouter",
        label="OpenRouter",
        base_url="https://openrouter.ai/api/v1",
        default_model="nvidia/nemotron-3.5-super-vl:free",
        env_key="OPENROUTER_API_KEY",
        models=(
            "nvidia/nemotron-3.5-super-vl:free", "nvidia/nemotron-3-super-120b-a12b:free",
            "nvidia/nemotron-3-nano-30b-a3b:free", "stepfun/step-3.5-flash:free",
            "z-ai/glm-4.5-air:free", "arcee-ai/trinity-large-preview:free",
            "mistralai/devstral-2512:free",
        ),
    ),
    "routerai": ProviderSpec(
        id="routerai",
        label="RouterAI",
        base_url="https://routerai.ru/api/v1",
        default_model="x-ai/grok-4.7",
        env_key="ROUTERAI_API_KEY",
        models=(
            "x-ai/grok-4.7", "x-ai/grok-4.6", "typesafe/jev-1.14",
            "microsoft/microsoft-decision-1.1",
        ),
    ),
}

DEFAULT_PROVIDER = "hydra"
# Если в браузере ключа нет, запрос всегда идёт на серверный ключ Гидры
# с этой моделью — независимо от того, что выбрано в настройках.
SERVER_FALLBACK_PROVIDER = "hydra"
SERVER_FALLBACK_MODEL = "pro/glm-5.3-flash"


def catalog() -> list[dict]:
    return [spec.public() for spec in PROVIDERS.values()]


def resolve_provider(provider_id: str | None) -> ProviderSpec:
    raw = (provider_id or DEFAULT_PROVIDER).strip().lower()
    spec = PROVIDERS.get(raw)
    if spec is None:
        known = ", ".join(PROVIDERS)
        raise UnknownProvider(f"Неизвестный провайдер «{provider_id}». Доступны: {known}.")
    return spec


def clean_provider_key(provider_id: str, raw_key: str | None) -> str:
    """В contextual-chatbot ключ Hydra мог храниться с суффиксом ``$$`` — срезаем его."""
    key = str(raw_key or "").strip()
    if provider_id.strip().lower() == "hydra" and key.endswith("$$"):
        key = key[:-2].strip()
    return key


def resolve_model(provider: ProviderSpec, model: str | None) -> str:
    value = str(model or "").strip() or provider.default_model
    if len(value) > MAX_MODEL_LENGTH or not MODEL_RE.match(value):
        raise InvalidModel(
            f"Некорректное имя модели «{value[:40]}». Разрешены латиница, цифры и символы . / : - _"
        )
    return value


def resolve_api_key(provider: ProviderSpec, provided: str | None) -> str:
    """Приоритет: ключ из localStorage (пришёл в запросе) → env-ключ сервера.

    Пустая строка/пробелы означают «в браузере ключа нет», и тогда используется
    переменная окружения провайдера (на Vercel — Project Settings → Environment
    Variables). Ключ из запроса никогда не сохраняется на диске.
    """
    key = clean_provider_key(provider.id, provided)
    if not key:
        key = clean_provider_key(provider.id, os.getenv(provider.env_key, ""))
    if not key:
        raise MissingApiKey(provider)
    if len(key) > MAX_KEY_LENGTH:
        raise ProviderConfigError("API-ключ слишком длинный (лимит 4096 символов).")
    return key


def defaults() -> dict:
    spec = PROVIDERS[DEFAULT_PROVIDER]
    return {"provider": spec.id, "model": spec.default_model}
