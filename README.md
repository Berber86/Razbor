# RAZBOR — Этап 01: сборка контекста

Терминал приёма запроса и **блиц-калибровки контекста**. Пользователь пишет 1–3 предложения о тупике, Агент 1
(`Context_Gap_Analyzer`) разбирает формулировку с учётом накопленного профиля, задаёт 3–5 параметров реальности в один тап
плюс 1–2 острых открытых зонда — и на выходе получается валидированный `SessionContextPayload`, сохранённый в файл.

**Что этот этап НЕ делает (по ТЗ, сознательно):** не решает проблему, не генерирует выводы, не ведёт следующие
диалоговые шаги. Конечный артефакт — собранный и упакованный контекст + экран-инспектор для проверки качества работы агента.

---

## Быстрый старт

```bash
./run.sh            # создаст .venv, поставит зависимости, соберёт фронтенд, поднимет сервер
# → http://localhost:8000
```

Стек: **FastAPI + Pydantic v2** (бэкенд) и **React + TypeScript + Vite** (фронтенд). Собранный фронтенд лежит в
`backend/app/static` и раздаётся тем же процессом uvicorn — один порт, один процесс.

### Режим разработки (фронтенд с HMR)

```bash
# терминал 1
DEV=1 ./run.sh                      # uvicorn --reload :8000
# терминал 2
cd web && npm install && npm run dev   # vite :5173, /api проксируется на :8000
```

### Тесты

```bash
.venv/bin/python -m pytest backend/tests -q     # 15 тестов: весь поток, валидация, пропуск, guard профиля
```

---

## Подключение реальной LLM

Сейчас по умолчанию `USE_MOCK_LLM=true`: весь поток работает на детерминированном мок-мозге без сети и ключей.
Интерфейс, файлы сессий, валидация и инспектор при этом полностью живые.

**Единственная точка интеграции** — функция `_call_real_llm` в
[`backend/app/services/llm_client.py`](backend/app/services/llm_client.py).

```python
# backend/app/services/llm_client.py
def _call_real_llm(system_prompt: str, user_prompt: str, json_schema: dict) -> str:
    """Замени тело своим вызовом. Верни СЫРОЙ текст ответа модели (JSON-объект)."""
```

Сигнатура модуля, которой пользуется агент:

```python
from backend.app.services import llm_client

result = llm_client.call_structured(
    system_prompt=...,   # prompts/context_gap_analyzer.md + приложенная JSON Schema
    user_prompt=...,     # запрос + профиль + дата
    json_schema=...,     # Agent1Output.model_json_schema()
    schema_model=Agent1Output,   # необязательно: сразу валидирует и возвращает dict
)
result.data          # dict, прошедший валидацию по схеме
result.mode          # "mock" | "live"
result.latency_ms    # для лога сессии
```

Что уже сделано за тебя в этом слое:

- `USE_MOCK_LLM` читается на **каждый** вызов — можно переключать режим без перезапуска кода;
- ответ модели чистится от markdown-обёрток (` ```json `), ищется первый валидный JSON-объект;
- ответ валидируется Pydantic-моделью `Agent1Output`; при нарушении контракта в live-режиме делается **один ремонт-ретрай**
  с сообщением модели, что именно сломано;
- ошибки разведены: `LLMNotConfigured` → HTTP 503, `LLMContractError` → HTTP 502;
- метаданные вызова (`mode`, `model`, `latency_ms`, `attempts`) пишутся в файл сессии.

Точная схема ответа лежит в [`prompts/agent1_output_schema.json`](prompts/agent1_output_schema.json) — её же получает и
модель (как JSON Schema), и валидатор.

### Порядок переключения

```bash
cp .env.example .env
# .env
USE_MOCK_LLM=false
LLM_MODEL=твоя-модель
LLM_API_KEY=...
LLM_BASE_URL=https://твой-эндпоинт/v1
```

Затем реализуй `_call_real_llm` (в файле уже лежит рабочий набросок для OpenAI-совместимого `chat/completions`
со `response_format: json_schema`). Если провайдер не поддерживает structured outputs — ничего страшного:
`llm_client` сам распарсит JSON из текста и провалидирует его.

Системный промпт Агента 1 правится в [`prompts/context_gap_analyzer.md`](prompts/context_gap_analyzer.md). JSON Schema
подмешивается в конец system-промпта автоматически из Pydantic-моделей — менять схему в двух местах не нужно.

---

## API

| метод | путь | что делает |
|---|---|---|
| `GET` | `/api/health` | режим LLM, модель, статус профиля |
| `POST` | `/api/session/start` | `{ "query": "..." }` → `session_id`, `initial_extraction`, `calibration_schema` |
| `POST` | `/api/session/{id}/calibrate` | `{ "selected_chips": {...}, "optional_answers": {...}, "skipped": bool }` → полный файл сессии с `final_context_payload` |
| `GET` | `/api/session/{id}` | прочитать сохранённую сессию |
| `GET` | `/api/sessions` | последние сессии |
| `GET` | `/api/profile` | профиль (только чтение) |

`selected_chips` — словарь `group_id → [option_id, ...]`. Для группы в режиме `single` допускается только один id.
Неизвестные группы/опции, лишние выборы в single-choice и посторонние `optional_questions` возвращают **422** с
человеческим списком ошибок. `skipped: true` игнорирует переданные ответы и фиксирует честный пропуск.

Пример без интерфейса:

```bash
curl -s localhost:8000/api/session/start -H 'Content-Type: application/json' \
  -d '{"query":"Хочу уйти из найма, но третий год не могу начать."}' > /tmp/start.json

# взять id группы и опции
python3 -c "import json;d=json.load(open('/tmp/start.json'));print([(g['id'],[o['id'] for o in g['options']]) for g in d['calibration_schema']['chip_groups']])"

SID=$(python3 -c "import json;print(json.load(open('/tmp/start.json'))['session_id'])")
curl -s -X POST "localhost:8000/api/session/$SID/calibrate" -H 'Content-Type: application/json' \
  -d '{"selected_chips":{"deadline":["within_month"]},"optional_answers":{},"skipped":false}'
```

---

## Данные

### Профиль — `data/user_profile.json` (read-only)

Четыре слоя, ровно как в ТЗ:

1. `traits_and_cognitive` — устойчивые черты и когнитивные паттерны (`id`, `label`, `confidence`);
2. `life_nuances` — обстоятельства и жёсткие ограничения (`id`, `category`, `fact`, `impact_weight`, `expires_at`);
3. `contradictions_and_defenses` — расхождения между словами и поведением (`declared`, `observed_pattern`, `defense_mechanism`);
4. `blind_spots` — латентные подозрения (`domain`, `note`).

В тестовых данных есть **истёкший факт** (оффер сгорел в августе): агент обязан помечать его `stale` и перепроверять, а не
использовать как данность. Это же поведение проверяется тестом.

### Лог сессии — `data/sessions/{session_id}.json`

Пишется пошагово: `raw_query` → `initial_extraction` → `calibration_schema` → `calibration_answers` →
`final_context_payload`, плюс `llm` (режим/модель/латентность) и `events` (журнал шагов: создание, вызов агента,
срабатывания guard'а профиля, пропуск калибровки, сборка payload'а). Запись атомарная (tmp + replace).

Пример реального прогона: [`examples/sample_session.json`](examples/sample_session.json).

### Двойная защита от «переспрашивания»

Даже если реальная модель предложит вопрос про то, что уже есть в актуальном профиле, `context_gap_analyzer` отбросит
такую группу (guard по категориям `finance` / `dependents` / `energy` / `housing` / `employment` / `options`) и запишет это
событие в журнал сессии. Пол — 3 группы, контракт не ломается.

---

## Интерфейс

Три состояния одного экрана, тёмный аналитический терминал:

1. **Вход** — одно поле, `Ctrl/Cmd + Enter`, минимум текста, 3 тестовые формулировки в один клик.
2. **Калибровка** — «Уточнение поля боя (можно пропустить)»: блок «уже в профиле — не переспрашиваю», чипсы по параметрам
   (single/multi, явное active-состояние), 1–2 зонда с пометкой `необязательно`, кнопки `Передать контекст →` и
   `Пропустить калибровку`.
3. **Инспектор** — полнота контекста, сборка ситуации, дословный запрос, «что считано между строк» (лингвистические
   маркеры с цитатами + расхождения с профилем), нюансы профиля (с пометкой истёкших), параметры калибровки, открытые
   ответы, оставшиеся белые пятна, handoff-заметки, журнал сессии, сырой JSON (просмотр/копирование/скачивание) и
   `Новая проверка`.

---

## Структура

```
backend/app/
  main.py                 # FastAPI + раздача собранного фронтенда
  api.py                  # /api/session/start, /api/session/{id}/calibrate, health, чтение сессий
  config.py               # пути, USE_MOCK_LLM, метка модели
  schemas.py              # контракты: Agent1Output, SessionFile, FinalContextPayload
  store.py                # профиль (read-only), атомарная запись сессий, события
  services/
    llm_client.py         # ← единственная точка подключения провайдера
    mock_llm.py           # детерминированный мок-анализ запроса и профиля
    prompts.py            # system + user prompt, JSON Schema из Pydantic
    context_gap_analyzer.py  # Агент 1 + guard профиля + санитайзер контракта
    context_assembler.py  # валидация ответов, сборка final_context_payload, полнота, handoff
backend/tests/            # 15 тестов потока
prompts/
  context_gap_analyzer.md # системный промпт Агента 1
  agent1_output_schema.json
data/
  user_profile.json       # read-only профиль (тестовый пример)
  sessions/               # логи сессий (в git не попадают)
web/                      # React + TS + Vite
```

---

## Как проверялся поток

Автотестами (`USE_MOCK_LLM=true`, изолированные сессии в tmp):

- старт сессии: домен/тип тупика/срочность, 3–5 групп × 2–4 опции, 1–2 зонда, чтение профиля;
- сохранение сессии на каждом шаге с журналом событий;
- полная калибровка → `final_context_payload` с подтверждёнными параметрами, фактами профиля, маркерами, открытыми
  ответами, полнотой и handoff-заметками; файл на диске совпадает с ответом API;
- **полный пропуск калибровки**: `skipped`, полнота `0%`/`low`, белые пятна остаются в payload, зонды помечены как
  неотработанные, handoff запрещает считать параметры известными; чипсы, присланные вместе со `skipped`, игнорируются;
- guard профиля: агент не спрашивает про подушку/ипотеку, но спрашивает про истёкший оффер;
- валидация: неизвестная опция, два ответа в single-choice, неизвестная/некорректная сессия, короткий запрос → 422/404;
- live-режим без провайдера → 503, сломанный JSON модели → 502.

Ручной чек-лист в браузере: введи запрос → панель калибровки (проверь один tap и multi) → `Передать контекст` →
инспектор → `Сырой JSON` → `Новая проверка` → тот же запрос → `Пропустить калибровку` → инспектор с баннером о пропуске.

---

## Дальше (вне Итерации 1)

`final_context_payload` — точка стыка со следующим этапом. В нём уже есть: жёсткая сборка ситуации, подтверждённые
параметры реальности с источником (`calibration` / `profile`), факты профиля с флагом `stale`, лингвистические флаги,
расхождения, открытые ответы, список белых пятен, оценка полноты и `handoff_notes` — что следующему этапу запрещено
предполагать и что проверять первым.
