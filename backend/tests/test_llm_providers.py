"""Провайдеры, ключи и реальный OpenAI-совместимый вызов (транспорт подменяется).

Ключ приходит из настроек браузера вместе с запросом — как в SEXTANT. Проверяем:
каталог без секретов, fallback на env-ключ, чистку суффикса ``$$``, деградацию
формата ответа, маппинг ошибок провайдера и отсутствие ключа в файле сессии.
"""

from __future__ import annotations

import json
import time

import pytest

from backend.app.services import llm_client, mock_llm, providers
from backend.tests.conftest import CAREER_QUERY

LIVE_KEY = "hydra-live-key-0123456789"


def _agent1_payload_from_request(payload: dict) -> str:
    """Мок-транспорт: собирает валидный ответ Агента 1 из того же промпта."""
    system_prompt = payload["messages"][0]["content"]
    user_prompt = payload["messages"][1]["content"]
    return mock_llm.generate(system_prompt=system_prompt, user_prompt=user_prompt)


def _chat_completion(text: str, finish: str = "stop") -> str:
    return json.dumps(
        {
            "id": "chatcmpl-test",
            "choices": [{"index": 0, "message": {"role": "assistant", "content": text}, "finish_reason": finish}],
            "usage": {"completion_tokens": 812},
        }
    )


@pytest.fixture()
def captured(monkeypatch):
    """Подменяет сетевой транспорт и запоминает запросы."""
    calls: list[dict] = []

    def fake_post(url, headers, payload, timeout):  # noqa: ANN001, ARG001
        calls.append({"url": url, "headers": dict(headers), "payload": payload, "timeout": timeout})
        body = _chat_completion(_agent1_payload_from_request(payload))
        return 200, {"x-request-id": "req_live_test"}, body

    monkeypatch.setattr(llm_client, "_post_json", fake_post)
    return calls


def _live_start(client, monkeypatch, api_key: str = LIVE_KEY, provider: str = "hydra", model: str = "grok-4.7"):
    monkeypatch.setenv("USE_MOCK_LLM", "false")
    monkeypatch.delenv("HYDRA_API_KEY", raising=False)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    return client.post(
        "/api/session/start",
        json={
            "query": CAREER_QUERY,
            "llm": {"provider": provider, "model": model, "api_key": api_key},
        },
    )


def test_provider_catalog_has_no_secrets(client, monkeypatch):
    monkeypatch.setenv("HYDRA_API_KEY", "env-secret-value")
    response = client.get("/api/llm/providers")
    assert response.status_code == 200
    body = response.json()

    assert body["mock_mode"] is True
    ids = [item["id"] for item in body["providers"]]
    assert ids == ["hydra", "openrouter", "routerai"]
    hydra = next(item for item in body["providers"] if item["id"] == "hydra")
    assert hydra["base_url"].startswith("https://")
    assert hydra["default_model"] == "pro/glm-5.3-flash"
    assert hydra["env_key_configured"] is True
    assert hydra["models"]
    assert "env-secret-value" not in response.text
    assert body["defaults"] == {"provider": "hydra", "model": "pro/glm-5.3-flash"}


def test_provider_models_match_cad_catalog(client):
    """Каталог моделей синхронизирован с CAD (llm_parser.PROVIDERS_CATALOG)."""
    body = client.get("/api/llm/providers").json()
    by_id = {item["id"]: item for item in body["providers"]}

    hydra = by_id["hydra"]
    assert hydra["default_model"] == "pro/glm-5.3-flash"
    assert hydra["models"][0] == "grok-4.7"
    assert len(hydra["models"]) == 33
    assert {"gpt-6-astra", "claude-opus-5.5", "gemini-3.8-flash", "pro/deepseek-v4.1-flash-1017"} <= set(
        hydra["models"]
    )

    openrouter = by_id["openrouter"]
    assert openrouter["default_model"] == openrouter["models"][0] == "nvidia/nemotron-3.5-super-vl:free"
    assert len(openrouter["models"]) == 7
    assert "stepfun/step-3.5-flash:free" in openrouter["models"]

    routerai = by_id["routerai"]
    assert routerai["default_model"] == routerai["models"][0] == "x-ai/grok-4.7"
    assert len(routerai["models"]) == 4


def test_live_call_uses_request_key_and_does_not_persist_it(client, monkeypatch, captured):
    response = _live_start(client, monkeypatch)
    assert response.status_code == 200, response.text

    body = response.json()
    assert body["llm"]["mode"] == "live"
    assert body["llm"]["provider"] == "hydra"
    assert body["llm"]["model"] == "grok-4.7"
    assert body["llm"]["response_format"] == "json_schema"
    assert body["llm"]["request_id"] == "req_live_test"

    # ключ действительно ушёл провайдеру в Authorization
    assert captured[0]["headers"]["Authorization"] == f"Bearer {LIVE_KEY}"
    assert captured[0]["url"] == "https://api.hydraai.ru/v1/chat/completions"
    assert captured[0]["payload"]["response_format"]["type"] == "json_schema"

    # и не попал ни в файл сессии, ни в публичный ответ
    raw = (client.sessions_dir / f"{body['session_id']}.json").read_text(encoding="utf-8")
    assert LIVE_KEY not in raw
    assert LIVE_KEY not in response.text
    assert "session_created" in raw


def test_llm_timeout_budget_is_170_for_request(client, monkeypatch, captured):
    """Middleware даёт LLM-вызову 170 секунд ожидания на HTTP-запрос."""
    monkeypatch.setenv("USE_MOCK_LLM", "false")
    monkeypatch.delenv("HYDRA_API_KEY", raising=False)
    response = client.post(
        "/api/session/start",
        json={"query": CAREER_QUERY, "llm": {"provider": "hydra", "model": "grok-4.7", "api_key": LIVE_KEY}},
    )
    assert response.status_code == 200, response.text
    assert captured[0]["timeout"] == pytest.approx(170, abs=1.0)


def test_llm_timeout_budget_clamps_sequential_calls():
    """Второй вызов внутри запроса получает остаток бюджета, а не новые 170 секунд."""
    token = llm_client.start_llm_timeout_budget(0.2)
    try:
        assert llm_client.remaining_llm_timeout(170) <= 0.2
        time.sleep(0.25)
        assert llm_client.remaining_llm_timeout(170) == 0
    finally:
        llm_client.reset_llm_timeout_budget(token)
    assert llm_client.remaining_llm_timeout(170) == 170


def test_exhausted_llm_budget_reports_clear_error():
    """Когда 170 секунд на запрос исчерпаны, пользователь видит причину, а не 504."""
    from backend.app.schemas import LLMSettings

    token = llm_client.start_llm_timeout_budget(0)
    try:
        with pytest.raises(llm_client.LLMProviderError) as exc:
            llm_client._call_real_llm(  # noqa: SLF001 — проверяем границу бюджета без сети
                "system",
                "user",
                {},
                LLMSettings(provider="hydra", model="grok-4.7", api_key="test-key"),
            )
    finally:
        llm_client.reset_llm_timeout_budget(token)

    assert "исчерпан общий лимит ожидания 170 секунд" in str(exc.value)
    assert any("170" in line for line in exc.value.diagnostics)


def test_env_key_is_used_as_fallback(client, monkeypatch, captured):
    monkeypatch.setenv("USE_MOCK_LLM", "false")
    monkeypatch.setenv("HYDRA_API_KEY", "env-hydra-key$$")
    response = client.post(
        "/api/session/start",
        json={"query": CAREER_QUERY, "llm": {"provider": "hydra", "model": "grok-4.7", "api_key": ""}},
    )
    assert response.status_code == 200, response.text
    # суффикс $$ из contextual-chatbot срезается, как в CAD clean_provider_key
    assert captured[0]["headers"]["Authorization"] == "Bearer env-hydra-key"
    # без ключа браузера серверный профиль фиксирован: Гидра + pro/glm-5.3-flash
    assert captured[0]["payload"]["model"] == "pro/glm-5.3-flash"


def test_request_key_wins_over_env_key(client, monkeypatch, captured):
    """Ключ из localStorage (в запросе) приоритетнее env-ключа Vercel."""
    monkeypatch.setenv("USE_MOCK_LLM", "false")
    monkeypatch.setenv("HYDRA_API_KEY", "env-hydra-key")
    response = client.post(
        "/api/session/start",
        json={"query": CAREER_QUERY, "llm": {"provider": "hydra", "model": "grok-4.7", "api_key": LIVE_KEY}},
    )
    assert response.status_code == 200, response.text
    assert captured[0]["headers"]["Authorization"] == f"Bearer {LIVE_KEY}"
    assert "env-hydra-key" not in captured[0]["headers"]["Authorization"]


def test_whitespace_request_key_falls_back_to_env_key(client, monkeypatch, captured):
    """Пробелы в поле ключа браузера — это «ключа нет», а не ключ из пробелов."""
    monkeypatch.setenv("USE_MOCK_LLM", "false")
    monkeypatch.setenv("HYDRA_API_KEY", "env-hydra-key")
    response = client.post(
        "/api/session/start",
        json={"query": CAREER_QUERY, "llm": {"provider": "hydra", "model": "grok-4.7", "api_key": "   "}},
    )
    assert response.status_code == 200, response.text
    assert captured[0]["headers"]["Authorization"] == "Bearer env-hydra-key"
    assert captured[0]["payload"]["model"] == "pro/glm-5.3-flash"


def test_server_key_ignores_selected_provider_and_locks_hydra_glm(client, monkeypatch, captured):
    """Серверный ключ не уходит чужому провайдеру: пустой ключ браузера → Гидра + glm."""
    monkeypatch.setenv("USE_MOCK_LLM", "false")
    monkeypatch.setenv("HYDRA_API_KEY", "env-hydra-key")
    monkeypatch.setenv("OPENROUTER_API_KEY", "or-env-key")
    response = client.post(
        "/api/session/start",
        json={
            "query": CAREER_QUERY,
            "llm": {"provider": "openrouter", "model": "stepfun/step-3.5-flash:free", "api_key": ""},
        },
    )
    assert response.status_code == 200, response.text
    assert captured[0]["url"].startswith("https://api.hydraai.ru/v1")
    assert captured[0]["payload"]["model"] == "pro/glm-5.3-flash"
    assert captured[0]["headers"]["Authorization"] == "Bearer env-hydra-key"
    assert "or-env-key" not in captured[0]["headers"]["Authorization"]


def test_openrouter_headers_and_model(client, monkeypatch, captured):
    monkeypatch.setenv("USE_MOCK_LLM", "false")
    monkeypatch.setenv("OPENROUTER_API_KEY", "or-key-123")
    response = client.post(
        "/api/session/start",
        json={
            "query": CAREER_QUERY,
            "llm": {"provider": "openrouter", "model": "stepfun/step-3.5-flash:free", "api_key": "or-browser-key"},
        },
    )
    assert response.status_code == 200, response.text
    headers = captured[0]["headers"]
    assert headers["Authorization"] == "Bearer or-browser-key"
    assert headers["X-Title"] == "RAZBOR"
    assert "HTTP-Referer" in headers
    assert captured[0]["url"].startswith("https://openrouter.ai/api/v1")
    assert captured[0]["payload"]["reasoning"]["max_tokens"] == 160


def test_response_format_falls_back_to_json_object(client, monkeypatch):
    monkeypatch.setenv("USE_MOCK_LLM", "false")
    monkeypatch.delenv("HYDRA_API_KEY", raising=False)
    calls: list[dict] = []

    def fake_post(url, headers, payload, timeout):  # noqa: ANN001, ARG001
        calls.append(payload)
        if len(calls) == 1:
            return 400, {}, json.dumps({"error": {"message": "response_format json_schema is not supported"}})
        return 200, {}, _chat_completion(_agent1_payload_from_request(payload))

    monkeypatch.setattr(llm_client, "_post_json", fake_post)
    response = client.post(
        "/api/session/start",
        json={"query": CAREER_QUERY, "llm": {"provider": "hydra", "model": "grok-4.7", "api_key": LIVE_KEY}},
    )
    assert response.status_code == 200, response.text
    assert len(calls) == 2
    assert calls[0]["response_format"]["type"] == "json_schema"
    assert calls[1]["response_format"]["type"] == "json_object"
    assert response.json()["llm"]["response_format"] == "json_object"


def test_provider_auth_error_is_redacted_and_mapped(client, monkeypatch):
    monkeypatch.setenv("USE_MOCK_LLM", "false")
    monkeypatch.delenv("HYDRA_API_KEY", raising=False)

    def fake_post(url, headers, payload, timeout):  # noqa: ANN001, ARG001
        return 401, {"x-request-id": "req_401"}, json.dumps({"error": {"message": f"invalid api key {LIVE_KEY}"}})

    monkeypatch.setattr(llm_client, "_post_json", fake_post)
    response = client.post(
        "/api/session/start",
        json={"query": CAREER_QUERY, "llm": {"provider": "hydra", "model": "grok-4.7", "api_key": LIVE_KEY}},
    )
    assert response.status_code == 502
    detail = response.json()["detail"]
    assert detail["message"].startswith("Провайдер отклонил ключ")
    assert any("HTTP: 401" in line for line in detail["diagnostics"])
    assert any("Request ID: req_401" in line for line in detail["diagnostics"])
    assert LIVE_KEY not in response.text
    assert "[ключ скрыт]" in response.text


def test_empty_content_is_reported_with_diagnostics(client, monkeypatch):
    monkeypatch.setenv("USE_MOCK_LLM", "false")
    monkeypatch.delenv("HYDRA_API_KEY", raising=False)

    def fake_post(url, headers, payload, timeout):  # noqa: ANN001, ARG001
        return 200, {}, _chat_completion("", finish="length")

    monkeypatch.setattr(llm_client, "_post_json", fake_post)
    response = client.post(
        "/api/session/start",
        json={"query": CAREER_QUERY, "llm": {"provider": "hydra", "model": "grok-4.7", "api_key": LIVE_KEY}},
    )
    assert response.status_code == 502
    detail = response.json()["detail"]
    assert "reasoning" in detail["message"]
    assert any("finish_reason: length" in line for line in detail["diagnostics"])


def test_timeout_is_mapped(client, monkeypatch):
    monkeypatch.setenv("USE_MOCK_LLM", "false")
    monkeypatch.delenv("HYDRA_API_KEY", raising=False)

    import httpx

    def fake_post(url, headers, payload, timeout):  # noqa: ANN001, ARG001
        raise httpx.ConnectTimeout("timed out")

    monkeypatch.setattr(llm_client, "_post_json", fake_post)
    response = client.post(
        "/api/session/start",
        json={"query": CAREER_QUERY, "llm": {"provider": "hydra", "model": "grok-4.7", "api_key": LIVE_KEY}},
    )
    assert response.status_code == 502
    assert "таймаут" in response.json()["detail"]["message"]


def test_bad_provider_and_model_are_rejected(client, monkeypatch):
    monkeypatch.setenv("USE_MOCK_LLM", "false")
    bad_provider = client.post(
        "/api/session/start",
        json={"query": CAREER_QUERY, "llm": {"provider": "nope", "model": "x", "api_key": "k"}},
    )
    assert bad_provider.status_code == 422
    assert "Неизвестный провайдер" in bad_provider.json()["detail"]["message"]

    bad_model = client.post(
        "/api/session/start",
        json={"query": CAREER_QUERY, "llm": {"provider": "hydra", "model": "модель с пробелом", "api_key": "k"}},
    )
    assert bad_model.status_code == 422
    assert "Некорректное имя модели" in bad_model.json()["detail"]["message"]


def test_provider_key_cleaning_hydra_suffix():
    spec = providers.resolve_provider("hydra")
    assert providers.clean_provider_key("hydra", " abc$$ ") == "abc"
    assert providers.clean_provider_key("routerai", "abc$$") == "abc$$"
    assert providers.resolve_model(spec, "") == spec.default_model
    with pytest.raises(providers.InvalidModel):
        providers.resolve_model(spec, "bad model")
