import { useCallback, useEffect, useState } from 'react'
import { api, ApiError } from './api'
import { LlmSettingsDialog } from './components/LlmSettingsDialog'
import {
  DEFAULT_SETTINGS,
  PROVIDERS,
  activeKey,
  loadSettings,
  saveSettings,
  toRequestSettings,
} from './lib/llm-settings'
import type {
  CalibratePayload,
  Health,
  LLMSettings,
  ProvidersCatalog,
  SessionFile,
  StartResponse,
} from './types'
import { CalibrationScreen } from './screens/CalibrationScreen'
import { InputScreen } from './screens/InputScreen'
import { InspectorScreen } from './screens/InspectorScreen'
import { LoadingScreen } from './screens/LoadingScreen'

type Step = 'input' | 'loading' | 'calibrate' | 'result'

const STEPS = [
  { id: 'input', label: 'вход' },
  { id: 'calibrate', label: 'калибровка' },
  { id: 'result', label: 'инспектор' },
] as const

const sleep = (ms: number) => new Promise((resolve) => window.setTimeout(resolve, ms))

export default function App() {
  const [step, setStep] = useState<Step>('input')
  const [health, setHealth] = useState<Health | null>(null)
  const [catalog, setCatalog] = useState<ProvidersCatalog | null>(null)
  const [settings, setSettings] = useState<LLMSettings>(DEFAULT_SETTINGS)
  const [settingsOpen, setSettingsOpen] = useState(false)
  const [query, setQuery] = useState('')
  const [start, setStart] = useState<StartResponse | null>(null)
  const [session, setSession] = useState<SessionFile | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [errorDetails, setErrorDetails] = useState<string[]>([])
  const [errorDiagnostics, setErrorDiagnostics] = useState<string[]>([])

  useEffect(() => {
    setSettings(loadSettings())
    api
      .health()
      .then(setHealth)
      .catch(() => setHealth(null))
    api
      .providers()
      .then(setCatalog)
      .catch(() => setCatalog(null))
  }, [])

  useEffect(() => {
    window.scrollTo({ top: 0, behavior: 'smooth' })
  }, [step])

  const fail = useCallback((unknown: unknown) => {
    if (unknown instanceof ApiError) {
      setError(unknown.message)
      setErrorDetails(unknown.details)
      setErrorDiagnostics(unknown.diagnostics)
    } else {
      setError(unknown instanceof Error ? unknown.message : 'Неизвестная ошибка')
      setErrorDetails([])
      setErrorDiagnostics([])
    }
  }, [])

  const handleStart = async (text: string) => {
    setBusy(true)
    setError(null)
    setErrorDetails([])
    setErrorDiagnostics([])
    setQuery(text)
    setStep('loading')
    try {
      const [response] = await Promise.all([
        api.startSession(text, toRequestSettings(settings)),
        sleep(750),
      ])
      setStart(response)
      setStep('calibrate')
    } catch (unknown) {
      fail(unknown)
      setStep('input')
    } finally {
      setBusy(false)
    }
  }

  const handleCalibrate = async (payload: CalibratePayload) => {
    if (!start) return
    setBusy(true)
    setError(null)
    try {
      const response = await api.calibrate(start.session_id, {
        ...payload,
        session_snapshot: {
          raw_query: start.raw_query,
          initial_extraction: start.initial_extraction,
          calibration_schema: start.calibration_schema,
          llm: start.llm ?? null,
        },
      })
      setSession(response)
      setStep('result')
    } catch (unknown) {
      fail(unknown)
    } finally {
      setBusy(false)
    }
  }

  const handleSkip = () => handleCalibrate({ selected_chips: {}, optional_answers: {}, skipped: true })

  const handleSaveSettings = (next: LLMSettings) => {
    setSettings(saveSettings(next))
    setSettingsOpen(false)
  }

  const reset = () => {
    setStart(null)
    setSession(null)
    setQuery('')
    setError(null)
    setErrorDetails([])
    setErrorDiagnostics([])
    setStep('input')
  }

  const activeStage = step === 'loading' ? 'calibrate' : step
  const activeIndex = STEPS.findIndex((item) => item.id === activeStage)

  const providerMeta = PROVIDERS[settings.provider]
  const envConfigured = catalog?.providers.find((item) => item.id === settings.provider)?.env_key_configured
  const keyReady = activeKey(settings).length > 0 || Boolean(envConfigured)
  const serverMock = health?.llm_mode === 'mock'

  return (
    <div className="app">
      <div className="grid-bg" aria-hidden />

      <header className="topbar">
        <div className="brand">
          <div className="brand__mark">Р</div>
          <div className="brand__text">
            <span className="brand__name">РАЗБОР</span>
            <span className="brand__sub">stage 01 · context collection</span>
          </div>
        </div>

        <nav className="rail" aria-label="этапы">
          {STEPS.map((item, index) => {
            const state = index < activeIndex ? 'done' : index === activeIndex ? 'active' : 'todo'
            return (
              <div key={item.id} className={`rail__step rail__step--${state}`}>
                <span className="rail__num">{String(index + 1).padStart(2, '0')}</span>
                <span className="rail__label">{item.label}</span>
              </div>
            )
          })}
        </nav>

        <div className="badges">
          {health ? (
            <span className={`badge ${serverMock ? 'badge--warn' : 'badge--live'}`}>
              {serverMock ? 'mock llm' : 'live llm'}
            </span>
          ) : (
            <span className="badge badge--danger">api offline</span>
          )}

          <button
            className="llm-button"
            onClick={() => setSettingsOpen(true)}
            title="Настройки LLM: провайдер, модель, API-ключ"
            aria-haspopup="dialog"
          >
            <span className="llm-button__key" aria-hidden>
              ⚿
            </span>
            <span className="llm-button__provider">{providerMeta.label}</span>
            <span className="llm-button__model">{settings.model}</span>
            <span className={keyReady ? 'dot dot--live' : 'dot dot--warn'} aria-hidden />
          </button>
        </div>
      </header>

      {error && (
        <div className="notice notice--error" role="alert">
          <div>
            <b>Сбой:</b> {error}
            {errorDetails.length > 0 && (
              <ul className="notice__list">
                {errorDetails.map((detail) => (
                  <li key={detail}>{detail}</li>
                ))}
              </ul>
            )}
            {errorDiagnostics.length > 0 && (
              <ul className="notice__diagnostics">
                {errorDiagnostics.map((line) => (
                  <li key={line}>{line}</li>
                ))}
              </ul>
            )}
          </div>
          <button className="btn btn--ghost btn--small" onClick={() => setError(null)}>
            закрыть
          </button>
        </div>
      )}

      <main className="main">
        {step === 'input' && (
          <InputScreen health={health} busy={busy} initialQuery={query} onSubmit={handleStart} />
        )}
        {step === 'loading' && <LoadingScreen query={query} />}
        {step === 'calibrate' && start && (
          <CalibrationScreen start={start} busy={busy} onSubmit={handleCalibrate} onSkip={handleSkip} />
        )}
        {step === 'result' && session && <InspectorScreen session={session} onReset={reset} />}
      </main>

      <footer className="statusbar">
        <span className="statusbar__item statusbar__mode">
          <span className="dot" /> {health ? `режим ${health.llm_mode}` : 'нет данных'}
        </span>
        <span className="statusbar__item statusbar__llm">
          llm {providerMeta.label} / {settings.model} ·{' '}
          {activeKey(settings) ? 'ключ в браузере' : envConfigured ? 'ключ на сервере' : 'ключа нет'}
        </span>
        <span className="statusbar__item statusbar__grow">
          {session ? `сохранено · ${session.stage}` : start ? start.stage : 'ожидание запроса'}
        </span>
        <span className="statusbar__item statusbar__kbd">ctrl + enter</span>
      </footer>

      <LlmSettingsDialog
        open={settingsOpen}
        value={settings}
        catalog={catalog}
        serverMock={serverMock}
        onClose={() => setSettingsOpen(false)}
        onSave={handleSaveSettings}
      />
    </div>
  )
}
