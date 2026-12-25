import { useCallback, useEffect, useState } from 'react'
import { api, ApiError } from './api'
import { LlmSettingsDialog } from './components/LlmSettingsDialog'
import { RadarPanel } from './components/RadarPanel'
import {
  DEFAULT_SETTINGS,
  PROVIDERS,
  activeKey,
  loadSettings,
  saveSettings,
  toRequestSettings,
} from './lib/llm-settings'
import {
  HYPOTHESES_HINT,
  HYPOTHESES_OPTIONS,
  loadHypothesesCount,
  perSlice,
  saveHypothesesCount,
} from './lib/swarm-settings'
import type {
  CalibratePayload,
  Health,
  HypothesesCount,
  LLMSettings,
  ProbeAnswerPayload,
  ProbeAnswerResponse,
  ProvidersCatalog,
  SessionFile,
  StartResponse,
  SwarmInitResponse,
} from './types'
import { CalibrationScreen } from './screens/CalibrationScreen'
import { DiagnosisScreen } from './screens/DiagnosisScreen'
import { InputScreen } from './screens/InputScreen'
import { LoadingScreen } from './screens/LoadingScreen'
import { ProbeScreen } from './screens/ProbeScreen'
import { SynthesisScreen } from './screens/SynthesisScreen'

type Step = 'input' | 'loading' | 'calibrate' | 'synthesizing' | 'probes' | 'diagnosis'

const STEPS = [
  { id: 'input', label: 'вход' },
  { id: 'calibrate', label: 'калибровка' },
  { id: 'swarm', label: 'рой' },
  { id: 'diagnosis', label: 'итог' },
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
  const [hypothesesCount, setHypothesesCount] = useState<HypothesesCount>(16)
  const [swarm, setSwarm] = useState<SwarmInitResponse | null>(null)
  const [answer, setAnswer] = useState<ProbeAnswerResponse | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [errorDetails, setErrorDetails] = useState<string[]>([])
  const [errorDiagnostics, setErrorDiagnostics] = useState<string[]>([])

  useEffect(() => {
    setSettings(loadSettings())
    setHypothesesCount(loadHypothesesCount())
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

  /** Запуск Агента 2 сразу после калибровки: «Синтез N гипотез…» без ручного шага. */
  const runSwarm = useCallback(
    async (snapshot: SessionFile, count: HypothesesCount) => {
      setBusy(true)
      setError(null)
      setStep('synthesizing')
      try {
        const [response] = await Promise.all([
          api.initSwarm(snapshot.session_id, count, toRequestSettings(settings), snapshot),
          sleep(600),
        ])
        setSwarm(response)
        setAnswer(null)
        setSession({
          ...snapshot,
          stage: response.stage,
          hypotheses_count: response.hypotheses_count,
          hypotheses_swarm: response.hypotheses_swarm,
          current_probe: response.probe,
        })
        setStep('probes')
      } catch (unknown) {
        fail(unknown)
        setStep('calibrate')
      } finally {
        setBusy(false)
      }
    },
    [fail, settings],
  )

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
      setBusy(false)
      await runSwarm(response, hypothesesCount)
    } catch (unknown) {
      fail(unknown)
      setBusy(false)
    }
  }

  const handleSkip = () => handleCalibrate({ selected_chips: {}, optional_answers: {}, skipped: true })

  /** Ответ на зонд: бэкенд пересчитывает веса, мы держим свежий снапшот сессии. */
  const handleProbeAnswer = async (payload: ProbeAnswerPayload) => {
    const sessionId = session?.session_id ?? swarm?.session_id
    if (!session || !sessionId) return
    setBusy(true)
    setError(null)
    try {
      const response = await api.answerProbe(sessionId, payload, toRequestSettings(settings), session)
      setAnswer(response)
      setSession({
        ...session,
        stage: response.stage,
        hypotheses_count: response.hypotheses_count,
        hypotheses_swarm: response.hypotheses_swarm,
        current_probe: response.next_probe,
        diagnosis_summary: response.diagnosis_summary,
        probes_history: [...(session.probes_history ?? []), response.applied],
      })
      if (response.diagnosis_summary) setStep('diagnosis')
    } catch (unknown) {
      fail(unknown)
    } finally {
      setBusy(false)
    }
  }

  const handleCount = (next: HypothesesCount) => {
    setHypothesesCount(saveHypothesesCount(next))
  }

  const handleSaveSettings = (next: LLMSettings) => {
    setSettings(saveSettings(next))
    setSettingsOpen(false)
  }

  const reset = () => {
    setStart(null)
    setSession(null)
    setSwarm(null)
    setAnswer(null)
    setQuery('')
    setError(null)
    setErrorDetails([])
    setErrorDiagnostics([])
    setStep('input')
  }

  const activeStage =
    step === 'loading' ? 'calibrate' : step === 'synthesizing' || step === 'probes' ? 'swarm' : step
  const activeIndex = STEPS.findIndex((item) => item.id === activeStage)
  const swarmLocked = step === 'synthesizing' || step === 'probes' || step === 'diagnosis'

  const providerMeta = PROVIDERS[settings.provider]
  const envConfigured = catalog?.providers.find((item) => item.id === settings.provider)?.env_key_configured
  const keyReady = activeKey(settings).length > 0 || Boolean(envConfigured)
  const serverMock = health?.llm_mode === 'mock'

  const currentSwarm = answer?.hypotheses_swarm ?? swarm?.hypotheses_swarm ?? []
  const currentProbe = answer?.next_probe ?? swarm?.probe ?? null
  const probesUsed = answer?.probes_used ?? swarm?.probes_used ?? 0
  const activeCount = currentSwarm.filter((item) => item.status !== 'eliminated').length

  return (
    <div className="app">
      <div className="grid-bg" aria-hidden />

      <header className="topbar">
        <div className="brand">
          <div className="brand__mark">Р</div>
          <div className="brand__text">
            <span className="brand__name">РАЗБОР</span>
            <span className="brand__sub">
              {step === 'probes' || step === 'synthesizing' || step === 'diagnosis'
                ? `stage 02 · swarm ${hypothesesCount}`
                : 'stage 01 · context collection'}
            </span>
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
          <div className="swarm-pick" role="group" aria-label="размер роя гипотез">
            <span className="swarm-pick__label">рой</span>
            {HYPOTHESES_OPTIONS.map((option) => (
              <button
                key={option}
                type="button"
                className={`swarm-pick__btn${option === hypothesesCount ? ' swarm-pick__btn--on' : ''}`}
                aria-pressed={option === hypothesesCount}
                disabled={swarmLocked || busy}
                title={HYPOTHESES_HINT[option]}
                onClick={() => handleCount(option)}
              >
                {option}
              </button>
            ))}
            <span className="swarm-pick__hint">{perSlice(hypothesesCount)} на срез</span>
          </div>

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

      <main className={`main${step === 'probes' ? ' main--wide' : ''}`}>
        {step === 'input' && (
          <InputScreen health={health} busy={busy} initialQuery={query} onSubmit={handleStart} />
        )}
        {step === 'loading' && <LoadingScreen query={query} />}
        {step === 'calibrate' && start && (
          <CalibrationScreen start={start} busy={busy} onSubmit={handleCalibrate} onSkip={handleSkip} />
        )}
        {step === 'synthesizing' && (
          <SynthesisScreen count={hypothesesCount} perSlice={perSlice(hypothesesCount)} />
        )}

        {step === 'probes' && session && currentProbe && (
          <div className="split">
            <div className="split__main">
              <ProbeScreen
                session={session}
                probe={currentProbe}
                swarm={currentSwarm}
                hypothesesCount={swarm?.hypotheses_count ?? hypothesesCount}
                probesUsed={probesUsed}
                minProbes={answer?.min_probes ?? swarm?.min_probes ?? 1}
                maxProbes={answer?.max_probes ?? swarm?.max_probes ?? 3}
                lastRead={answer?.applied.read ?? null}
                lastUpdates={answer?.applied.weight_updates ?? []}
                busy={busy}
                error={error}
                onSubmit={handleProbeAnswer}
              />
            </div>

            {currentSwarm.length > 0 && (
              <RadarPanel
                swarm={currentSwarm}
                hypothesesCount={swarm?.hypotheses_count ?? hypothesesCount}
                probesUsed={probesUsed}
              />
            )}
          </div>
        )}

        {step === 'diagnosis' && answer?.diagnosis_summary && (
          <DiagnosisScreen
            swarm={currentSwarm}
            summary={answer.diagnosis_summary}
            probes={session?.probes_history ?? []}
            hypothesesCount={swarm?.hypotheses_count ?? hypothesesCount}
            onReset={reset}
          />
        )}
      </main>

      <footer className="statusbar">
        <span className="statusbar__item statusbar__mode">
          <span className="dot" /> {health ? `режим ${health.llm_mode}` : 'нет данных'}
        </span>
        <span className="statusbar__item statusbar__llm">
          llm {providerMeta.label} / {settings.model} ·{' '}
          {activeKey(settings) ? 'ключ в браузере' : envConfigured ? 'ключ на сервере' : 'ключа нет'}
        </span>
        <span className="statusbar__item statusbar__swarm">
          {step === 'probes' || step === 'diagnosis'
            ? `рой ${hypothesesCount} · живых ${activeCount} · зондов ${probesUsed}`
            : `рой ${hypothesesCount} (${perSlice(hypothesesCount)} на срез)`}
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
