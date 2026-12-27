import { useEffect, useMemo, useState } from 'react'
import {
  MODEL_PATTERN,
  PROVIDERS,
  PROVIDER_IDS,
  SERVER_FALLBACK_MODEL,
  SERVER_FALLBACK_PROVIDER,
  activeKey,
  apiKeySource,
  providerHost,
  serverKeySource,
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

const KEY_SOURCE_LABELS = {
  browser: 'ключ в браузере',
  server: 'ключ на сервере',
  missing: 'ключ не задан',
  unknown: 'проверяем ключ',
} as const

function modelCountLabel(count: number): string {
  const tail = count % 100
  const last = count % 10
  if (last === 1 && tail !== 11) return `${count} модель`
  if (last >= 2 && last <= 4 && (tail < 12 || tail > 14)) return `${count} модели`
  return `${count} моделей`
}

export function LlmSettingsDialog({ open, value, catalog, serverMock, onClose, onSave }: Props) {
  const [draft, setDraft] = useState<LLMSettings>(value)
  const [reveal, setReveal] = useState(false)
  const [modelQuery, setModelQuery] = useState('')
  const [manualModel, setManualModel] = useState(false)

  useEffect(() => {
    if (open) {
      setDraft(value)
      setReveal(false)
      setModelQuery('')
      const known = suggestionsFor(value.provider, catalog)
      setManualModel(Boolean(value.model.trim()) && !known.includes(value.model.trim()))
    }
    // catalog намеренно не в зависимостях: его загрузка не должна сбрасывать черновик.
    // eslint-disable-next-line react-hooks/exhaustive-deps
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
  const filteredModels = useMemo(() => {
    const query = modelQuery.trim().toLowerCase()
    if (!query) return suggestions
    return suggestions.filter((model) => model.toLowerCase().includes(query))
  }, [modelQuery, suggestions])
  const modelValid = MODEL_PATTERN.test(draft.model.trim())
  const keyPresent = activeKey(draft).length > 0
  const keySource = apiKeySource(provider, draft, catalog)
  const serverFallbackSource = serverKeySource(SERVER_FALLBACK_PROVIDER, catalog)
  const fallbackMeta = PROVIDERS[SERVER_FALLBACK_PROVIDER]
  const selectedIsDefault = draft.model.trim() === meta.defaultModel.trim()
  const manualCandidate = modelQuery.trim()

  if (!open) return null

  const changeProvider = (next: LLMProviderId) => {
    setDraft((current) => ({ ...current, provider: next, model: PROVIDERS[next].defaultModel }))
    setModelQuery('')
    setManualModel(false)
  }

  const setKey = (key: string) =>
    setDraft((current) => ({ ...current, keys: { ...current.keys, [current.provider]: key } }))

  const chooseModel = (model: string) => {
    setDraft((current) => ({ ...current, model }))
    setModelQuery('')
    setManualModel(false)
  }

  const toggleManualModel = () => {
    if (!manualModel) {
      setManualModel(true)
      setModelQuery('')
      return
    }
    setManualModel(false)
    if (!suggestions.includes(draft.model.trim())) {
      setDraft((current) => ({ ...current, model: meta.defaultModel }))
    }
  }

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
          Выбери провайдера карточкой, затем модель из каталога CAD. Сначала ключ берётся из localStorage этого браузера.
          Если своего ключа нет, работает серверный профиль: <b>{fallbackMeta.label}</b> и модель{' '}
          <b>{SERVER_FALLBACK_MODEL}</b>. В файлы сессий и логи ключ не попадает.
        </p>

        {!keyPresent && (
          <div className="notice notice--warn notice--inline">
            <span aria-hidden>◆</span>
            <span>
              В браузере нет ключа для {meta.label}: запросы уйдут через серверный профиль{' '}
              <b>{fallbackMeta.label} / {SERVER_FALLBACK_MODEL}</b>
              {serverFallbackSource === 'missing' ? ' — но серверный ключ Hydra не настроен, live-запрос не пройдёт.' : '.'}
              {' '}Провайдер и модель ниже начнут действовать после ввода собственного ключа.
            </span>
          </div>
        )}

        <span className="dialog__label">провайдер · каталог CAD</span>
        <div className="provider-grid" role="group" aria-label="Провайдер LLM">
          {PROVIDER_IDS.map((id) => {
            const source = apiKeySource(id, draft, catalog)
            const modelCount = suggestionsFor(id, catalog).length
            return (
              <button
                key={id}
                type="button"
                className={provider === id ? 'provider-card provider-card--active' : 'provider-card'}
                aria-pressed={provider === id}
                onClick={() => changeProvider(id)}
              >
                <span className="provider-card__top">
                  <span className="provider-card__name">{PROVIDERS[id].label}</span>
                  <span className="provider-card__check" aria-hidden>
                    ✓
                  </span>
                </span>
                <span className="provider-card__url">{providerHost(id)}</span>
                <span className={`provider-card__status provider-card__status--${source}`}>
                  <span className="dot" aria-hidden />
                  {KEY_SOURCE_LABELS[source]}
                </span>
                <span className="provider-card__count">{modelCountLabel(modelCount)}</span>
              </button>
            )
          })}
        </div>

        <div className="model-picker">
          <span className="dialog__label">модель · {meta.label}</span>
          <div className="model-picker__head">
            <div className="model-picker__selected">
              <span className="model-picker__name">{draft.model.trim() || 'модель не выбрана'}</span>
              <span className="model-picker__meta">
                {selectedIsDefault && <span className="model-picker__badge">по умолчанию</span>}
                <span>{modelCountLabel(suggestions.length)} в каталоге CAD</span>
                <span>·</span>
                <span className={`model-picker__source model-picker__source--${keySource}`}>
                  {KEY_SOURCE_LABELS[keySource]}
                </span>
              </span>
            </div>
            <button type="button" className="btn btn--ghost btn--small" onClick={toggleManualModel}>
              {manualModel ? 'выбрать из списка' : 'ввести вручную'}
            </button>
          </div>

          {manualModel ? (
            <div className="model-picker__manual">
              <input
                id="llm-model"
                className="dialog__input"
                list="llm-model-suggestions"
                value={draft.model}
                spellCheck={false}
                autoFocus
                onChange={(event) => setDraft((current) => ({ ...current, model: event.target.value }))}
                placeholder={`например, ${meta.defaultModel}`}
              />
              <datalist id="llm-model-suggestions">
                {suggestions.map((model) => (
                  <option key={model} value={model} />
                ))}
              </datalist>
              <p className="dialog__hint">
                Имя модели уйдёт провайдеру как есть. Разрешены латиница, цифры и символы . / : - _
              </p>
            </div>
          ) : (
            <>
              <input
                className="dialog__input model-picker__search"
                value={modelQuery}
                spellCheck={false}
                aria-label={`Поиск модели ${meta.label}`}
                placeholder="Найти модель: grok, claude, gemini…"
                onChange={(event) => setModelQuery(event.target.value)}
              />
              <div className="model-list" role="group" aria-label={`Модели ${meta.label}`}>
                {filteredModels.map((model) => {
                  const selected = model === draft.model.trim()
                  return (
                    <button
                      key={model}
                      type="button"
                      className={selected ? 'model-option model-option--active' : 'model-option'}
                      aria-pressed={selected}
                      onClick={() => chooseModel(model)}
                    >
                      <span className="model-option__name">{model}</span>
                      {model === meta.defaultModel && <span className="model-option__tag">по умолчанию</span>}
                      <span className="model-option__check" aria-hidden>
                        {selected ? '✓' : ''}
                      </span>
                    </button>
                  )
                })}
                {filteredModels.length === 0 && (
                  <div className="model-empty">
                    <p>В каталоге нет совпадений.</p>
                    {manualCandidate && MODEL_PATTERN.test(manualCandidate) && (
                      <button
                        type="button"
                        className="btn btn--ghost btn--small"
                        onClick={() => {
                          chooseModel(manualCandidate)
                          setManualModel(true)
                        }}
                      >
                        Использовать «{manualCandidate.slice(0, 48)}» вручную
                      </button>
                    )}
                  </div>
                )}
              </div>
            </>
          )}
          {!modelValid && <p className="dialog__error">Некорректное имя модели: латиница, цифры и символы . / : - _</p>}
        </div>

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
          {keyPresent
            ? ' · ключ из браузера имеет приоритет'
            : ` · без ключа в браузере запросы идут через серверный профиль ${fallbackMeta.label} / ${SERVER_FALLBACK_MODEL}`}
          {serverInfo?.env_key_configured ? ` · на сервере задан ${meta.envKey}` : ''}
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
