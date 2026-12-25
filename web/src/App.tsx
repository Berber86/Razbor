import { useEffect, useState } from 'react'
import { api, ApiError } from './api'
import type { CalibratePayload, Health, SessionFile, StartResponse } from './types'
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
  const [query, setQuery] = useState('')
  const [start, setStart] = useState<StartResponse | null>(null)
  const [session, setSession] = useState<SessionFile | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [errorDetails, setErrorDetails] = useState<string[]>([])

  useEffect(() => {
    api
      .health()
      .then(setHealth)
      .catch(() => setHealth(null))
  }, [])

  useEffect(() => {
    window.scrollTo({ top: 0, behavior: 'smooth' })
  }, [step])

  const fail = (unknown: unknown) => {
    if (unknown instanceof ApiError) {
      setError(unknown.message)
      setErrorDetails(unknown.details)
    } else {
      setError(unknown instanceof Error ? unknown.message : 'Неизвестная ошибка')
      setErrorDetails([])
    }
  }

  const handleStart = async (text: string) => {
    setBusy(true)
    setError(null)
    setErrorDetails([])
    setQuery(text)
    setStep('loading')
    try {
      const [response] = await Promise.all([api.startSession(text), sleep(750)])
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
      const response = await api.calibrate(start.session_id, payload)
      setSession(response)
      setStep('result')
    } catch (unknown) {
      fail(unknown)
    } finally {
      setBusy(false)
    }
  }

  const handleSkip = () => handleCalibrate({ selected_chips: {}, optional_answers: {}, skipped: true })

  const reset = () => {
    setStart(null)
    setSession(null)
    setQuery('')
    setError(null)
    setErrorDetails([])
    setStep('input')
  }

  const activeStage = step === 'loading' ? 'calibrate' : step
  const activeIndex = STEPS.findIndex((item) => item.id === activeStage)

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
            <>
              <span className={`badge ${health.llm_mode === 'mock' ? 'badge--warn' : 'badge--live'}`}>
                {health.llm_mode === 'mock' ? 'mock llm' : 'live llm'}
              </span>
              <span className="badge badge--ghost">{health.model}</span>
            </>
          ) : (
            <span className="badge badge--danger">api offline</span>
          )}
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
        <span className="statusbar__item">
          <span className="dot" /> {health ? `режим ${health.llm_mode}` : 'нет данных'}
        </span>
        <span className="statusbar__item">сессия {start?.session_id ?? '—'}</span>
        <span className="statusbar__item statusbar__grow">
          {session ? `сохранено · ${session.stage}` : start ? start.stage : 'ожидание запроса'}
        </span>
        <span className="statusbar__item">ctrl + enter</span>
      </footer>
    </div>
  )
}
