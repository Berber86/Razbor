# Razbor — аналитический терминал

**Итерация 1: только сборка контекста.** Пользователь вводит короткий запрос →
Агент 1 (Context_Gap_Analyzer) анализирует его против сохранённого профиля,
вскрывает недосказанное и собирает минимальный UI-пакет «блиц-калибровки» →
после ответов (или честного пропуска) сохраняется итоговый
`SessionContextPayload`. Никаких выводов, стратегий и диалогов на этом этапе —
только честно упакованный контекст для следующих итераций.

## Архитектура

```
frontend/ (React + Vite, тёмный «терминал»)          backend/ (FastAPI)
┌──────────────────────────────┐   POST /api/session/start        ┌─────────────────────────┐
│ 01 ввод запроса              │ ───────────────────────────────▶ │ Agent 1 (agent1.py)     │
│ 02 блиц-калибровка (чипсы)   │                                  │  · классификация        │
│ 03 инспектор контекста + JSON│ ◀── initial_extraction + schema ─│  · микро-лингвистика    │
└──────────────────────────────┘                                  │  · белые пятна, профиль │
        ▲                                                         └───────────┬─────────────┘
        │ POST /api/session/{id}/calibrate                                    │
        └── final_context_payload ◀── build_final_payload() ◀───────────────┘
                         │
              data/sessions/{session_id}.json   (+ data/user_profile.json — read-only)
```

### Файлы

| Путь | Назначение |
|---|---|
| `backend/main.py` | FastAPI-приложение: 2 основных эндпоинта + отдача собранного фронтенда |
| `backend/agent1.py` | Агент 1: первичный разбор запроса и упаковка финального payload. В mock-режиме — доменная эвристика |
| `backend/llm_client.py` | **Единственная точка вызова LLM** — `call_structured(system_prompt, user_prompt, json_schema)`. Провайдер подключается здесь |
| `backend/schemas.py` | Pydantic-схемы: `InitialExtraction`, `CalibrationSchema`, `FinalContextPayload` (= `SessionContextPayload`) |
| `backend/storage.py` | Файловое хранилище: профиль + сессии в `data/` |
| `backend/prompts/context_gap_analyzer.md` | Системный промпт Агента 1 (редактируемый, не зашит в код) |
| `data/user_profile.json` | Профиль пользователя: 4 слоя (см. ниже). На Итерации 1 — read-only |
| `frontend/src/App.jsx` | Три экрана: ввод → калибровка → инспектор контекста |

### Эндпоинты

```http
POST /api/session/start
{ "query": "меня заставляют работать сверхурочно, я должен терпеть…" }
→ { "session_id": "…", "initial_extraction": {…}, "calibration_schema": {…} }

POST /api/session/{session_id}/calibrate
{ "selected_chips": {"timeline": "week"}, "optional_answers": {}, "skipped": false }
→ SessionContextPayload (валидируется Pydantic, сохраняется в data/sessions/{id}.json)

GET  /api/session/{session_id}   → вся сессия целиком (для восстановления после перезагрузки)
GET  /api/health                 → { "status": "ok", "use_mock_llm": true|false }
```

### Структура `SessionContextPayload`

```jsonc
{
  "session_id": "…", "created_at": "…", "raw_query": "…",
  "domain": "career", "problem_type": "avoidance", "urgency_level": "high",
  "explicit_facts": […],
  "linguistic_analysis": [{ "marker": "…", "quote": "…", "interpretation": "…" }],
  "context_gaps": ["…"],                                    // 3–5 белых пятен
  "profile_insights": { "pulled_facts": […], "contradictions": […], "blind_spots": […] },
  "calibration": { "chips": {…}, "optional_answers": {…}, "skipped": false },
  "agent_summary": "…", "ready_for_next_stage": true
}
```

### Профиль (`data/user_profile.json`) — 4 слоя

1. `traits_and_cognitive` — устойчивые черты/паттерны (`label`, `confidence`).
2. `life_nuances` — текущие обстоятельства с весом и сроком жизни (`category`, `fact`, `impact_weight`, `expires_at`). **Просроченные не подтягиваются и не переспрашиваются.**
3. `contradictions_and_defenses` — расхождения «заявляю vs делаю» + защитные механизмы.
4. `blind_spots` — латентные подозрения из прошлых касаний.

Агент 1 **не переспрашивает** то, что уже закрыто актуальным `life_nuances`, а подтягивает это в `profile_insights.pulled_facts`.

---

## Быстрый старт (локально, без ключей — mock LLM)

```bash
# 1) бэкенд
cd backend
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
USE_MOCK_LLM=true uvicorn main:app --host 0.0.0.0 --port 8000

# 2) фронтенд (второй терминал) — dev-режим с прокси на :8000
cd ../frontend
npm install
npm run dev          # http://localhost:5173
```

Или одним процессом: соберите фронт (`npm run build` в `frontend/`) — FastAPI
сам отдаст `frontend/dist` вместе с API на http://localhost:8000.

В mock-режиме `agent1.py` работает как доменная эвристика: определяет
домен/тип тупика/срочность по ключевым словам, сканирует лингвистические
маркеры, считает белые пятна с учётом профиля и находит противоречия.
Весь UI и сохранение сессий работают в полном объёме — ключи не нужны.

Флаг задаётся переменной окружения `USE_MOCK_LLM` (`true`/`false`), по
умолчанию `true`. Удобно положить в `.env` (см. `.env.example`) и подгружать:
`set -a; source .env; set +a`.

---

## Подключение реальной LLM ⭐

Вся интеграция изолирована в **одном месте**: `backend/llm_client.py`, функция
`_call_real_llm(...)`. Никакой другой код трогать не нужно — Агент 1 всегда
вызывает абстрактный `call_structured(system_prompt, user_prompt, json_schema)`,
а системный промпт и JSON-схема ответа уже готовы (`prompts/context_gap_analyzer.md`
и `schemas.start_analysis_schema()`).

### Вариант A — OpenAI-совместимый endpoint (уже реализован)

```bash
USE_MOCK_LLM=false
LLM_API_KEY=sk-...                    # ключ вашего провайдера / прокси
LLM_BASE_URL=https://api.openai.com/v1   # или ваш совместимый endpoint
LLM_MODEL=gpt-4o-mini                    # любая модель с JSON Schema
```

### Вариант B — свой провайдер / SDK

Перепишите **только тело** `_call_real_llm(system_prompt, user_prompt, json_schema)`
в `backend/llm_client.py` под ваш SDK (Anthropic, локальная модель и т.д.),
сохранив сигнатуру и возврат `dict`, валидного относительно `json_schema`.
Например, для Anthropic: вызовите Messages API с принудительным structured
output по переданной схеме и верните распарсенный JSON-строкой ответ как dict.
`agent1.analyze()` сам провалидирует результат через Pydantic
(`StartAnalysis.model_validate(...)`) — если модель вернёт мусор, упадёт с
понятной ошибкой валидации на этапе `/start`.

> Минимум, который нужен от модели: следование системному промпту Агента 1 и
> возврат JSON строго по схеме `StartAnalysis` (см. `backend/schemas.py`).

---

## Что дальше (Итерация 2+, вне текущего объёма)

`ready_for_next_stage: true` в payload — точка стыковки. Следующий агент
(стратегический разбор) должен потреблять только сохранённый
`data/sessions/{session_id}.json`, не запрашивая пользователя повторно.
