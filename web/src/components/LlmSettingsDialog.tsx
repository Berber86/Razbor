import { useEffect, useMemo, useState } from 'react'
import {
  MODEL_PATTERN,
  PROVIDERS,
  PROVIDER_IDS,
  DEFAULT_SETTINGS,
  activeKey,
  suggestionsFor,
} from '../lib/llm-settings'
import type { LLMSettings, LLMProviderId, ProvidersCatalog } from '../types'

interface Props {
  open: boolean
  value: LLMSettings
  catalog: ProvidersCatalog | null
  serverMock: boolean
  onClose: () => void
  onSave: (next: LLMSettings) => void
}

export function LlmSettingsDialog({ open, value, catalog, serverMock, onClose, onSave }: Props) {
  const [draft, setDraft] = useState<LLMSettings>(value)
  const [reveal, setReveal] = useState(false)

  useEffect(() => {
    if (open) {
      setDraft(value)
      setReveal(false)
    }
  }, [open, value])

  useEffect(() => {
    if (!open) return
    const onKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape') onClose()
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [open, onClose])

  const provider = draft.provider
  const meta = PROVIDERS[provider]
  const serverInfo = catalog?.providers.find((item) => item.id === provider)
  const suggestions = useMemo(() => suggestionsFor(provider, catalog), [provider, catalog])
  const modelValid = MODEL_PATTERN.test(draft.model.trim())
  const keyPresent = activeKey(draft).length > 0

  if (!open) return null

  const changeProvider = (next: LLMProviderId) =>
    setDraft((current) => ({ ...current, provider: next, model: PROVIDERS[next].defaultModel }))

  const setKey = (key: string) =>
    setDraft((current) => ({ ...current, keys: { ...current.keys, [current.provider]: key } }))

  return (
    <div
      className="modal-backdrop"
      onMouseDown={(event) => {
        if (event.target === event.currentTarget) onClose()
      }}
    >
      <section className="dialog" role="dialog" aria-modal="true" aria-labelledby="llm-settings-title">
        <div className="dialog__head">
          <div className="dialog__icon" aria-hidden>
            ⚿
          </div>
          <div>
            <div className="dialog__kicker">подключение модели</div>
            <h2 id="llm-settings-title" className="dialog__title">
              Настройки LLM
            </h2>
          </div>
          <button className="dialog__close" onClick={onClose} aria-label="Закрыть">
            ✕
          </button>
        </div>

        {serverMock && (
          <div className="notice notice--warn notice--inline">
            Сервер в mock-режиме (<code>USE_MOCK_LLM=true</code>): провайдер и ключ сейчас не используются, разбор идёт
            локальным мок-агентом. Настройки сохраню — они понадобятся, когда режим переключат на live.
          </div>
        )}

        <p className="dialog__intro">
          Провайдер и модель используются Агентом 1 при разборе запроса. Ключ хранится только в этом браузере и
          приходит на сервер вместе с запросом — в файлы сессий и логи он не попадает.
        </p>

        <span className="dialog__label">провайдер · каталог совместим с CAD</span>
        <div className="provider-switch" role="group" aria-label="Провайдер LLM">
          {PROVIDER_IDS.map((id) => (
            <button
              key={id}
              type="button"
              className={provider === id ? 'provider-option provider-option--active' : 'provider-option'}
              aria-pressed={provider === id}
              onClick={() => changeProvider(id)}
            >
              {PROVIDERS[id].label}
              {(draft.keys[id] ?? '').trim() && <span className="provider-option__dot" aria-label="ключ сохранён" />}
            </button>
          ))}
        </div>

        <label className="dialog__label" htmlFor="llm-model">
          модель · можно ввести вручную
        </label>
        <input
          id="llm-model"
          className="dialog__input"
          list="llm-model-suggestions"
          value={draft.model}
          spellCheck={false}
          onChange={(event) => setDraft((current) => ({ ...current, model: event.target.value }))}
          placeholder={`например, ${meta.defaultModel}`}
        />
        <datalist id="llm-model-suggestions">
          {suggestions.map((model) => (
            <option key={model} value={model} />
          ))}
        </datalist>
        {!modelValid && <p className="dialog__error">Некорректное имя модели: латиница, цифры и символы . / : - _</p>}

        <label className="dialog__label" htmlFor="llm-api-key">
          api-ключ · {meta.envKey}
        </label>
        <div className="key-row">
          <input
            id="llm-api-key"
            className="dialog__input"
            type={reveal ? 'text' : 'password'}
            autoComplete="off"
            spellCheck={false}
            value={draft.keys[provider] ?? ''}
            onChange={(event) => setKey(event.target.value)}
            placeholder={`Ключ ${meta.label}`}
          />
          <button type="button" className="btn btn--ghost btn--small" onClick={() => setReveal((prev) => !prev)}>
            {reveal ? 'скрыть' : 'показать'}
          </button>
          <button
            type="button"
            className="btn btn--ghost btn--small"
            onClick={() => setKey('')}
            disabled={!keyPresent}
            title="Удалить сохранённый ключ этого провайдера"
          >
            очистить
          </button>
        </div>
        <p className="dialog__hint">
          {meta.baseUrl}
          {serverInfo?.env_key_configured
            ? ` · на сервере задан ${meta.envKey}, ключ в браузере не обязателен`
            : ` · серверного ${meta.envKey} нет, для live-режима нужен ключ здесь`}
        </p>

        <div className="key-warning">
          <span aria-hidden>⚠</span>
          <span>
            Ключ хранится в localStorage этого браузера. При запросе он проходит через API RAZBOR и передаётся
            провайдеру; не используйте общий компьютер.
          </span>
        </div>

        <div className="dialog__foot">
          <button className="btn btn--ghost" onClick={onClose} type="button">
            Отмена
          </button>
          <button
            className="btn btn--primary"
            type="button"
            disabled={!draft.model.trim() || !modelValid}
            onClick={() => onSave(draft)}
          >
            Сохранить настройки
          </button>
        </div>
      </section>
    </div>
  )
}

export function defaultKeys(): LLMSettings['keys'] {
  return { ...DEFAULT_SETTINGS.keys }
}
