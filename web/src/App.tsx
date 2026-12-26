import { useCallback, useEffect, useState } from 'react'
import { api, ApiError, setProfileMode } from './api'
import { LlmSettingsDialog } from './components/LlmSettingsDialog'
import { ModeSwitch } from './components/ModeSwitch'
import { ProfileXray } from './components/ProfileXray'
import { RadarPanel } from './components/RadarPanel'
import {
  DEFAULT_SETTINGS,
  PROVIDERS,
  activeKey,
  loadSettings,
  saveSettings,
  toRequestSettings,
} from './lib/llm-settings'
import { loadProfileMode, type ProfileMode } from './lib/profile-mode'
import {
  HYPOTHESES_HINT,
  HYPOTHESES_OPTIONS,
  loadHypothesesCount,
  perSlice,
  saveHypothesesCount,
} from './lib/swarm-settings'
import type {
  CalibratePayload,
  DossierAction,
  Health,
  HypothesesCount,
  LLMSettings,
  MemoryConsolidation,
  ProbeAnswerPayload,
  ProbeAnswerResponse,
  ProvidersCatalog,
  SessionFile,
  StartResponse,
  SwarmInitResponse,
} from './types'
import { CalibrationScreen } from './screens/CalibrationScreen'
import { DiagnosisScreen } from './screens/DiagnosisScreen'
import { DossierLoadingScreen } from './screens/DossierLoadingScreen'
import { DossierScreen } from './screens/DossierScreen'
import { InputScreen } from './screens/InputScreen'
import { LoadingScreen } from './screens/LoadingScreen'
import { ProbeScreen } from './screens/ProbeScreen'
import { SynthesisScreen } from './screens/SynthesisScreen'

type Step =
  | 'input'
  | 'loading'
  | 'calibrate'
  | 'synthesizing'
  | 'probes'
  | 'diagnosis'
  | 'dossier_loading'
  | 'dossier'

const STEPS = [
  { id: 'input', label: 'вход' },
  { id: 'calibrate', label: 'калибровка' },
  { id: 'swarm', label: 'рой' },
  { id: 'dossier', label: 'досье' },
] as const

const sleep = (ms: number) => new Promise((resolve) => window.setTimeout(resolve, ms))

export default function App() {
  const [step, setStep] = useState<Step>('input')
  const [health, setHealth] = useState<Health | null>(null)
  const [catalog, setCatalog] = useState<ProvidersCatalog | null>(null)
  const [settings, setSettings] = useState<LLMSettings>(DEFAULT_SETTINGS)
  const [settingsOpen, setSettingsOpen] = useState(false)
  const [profileOpen, setProfileOpen] = useState(false)
  const [profileMode, setProfileModeState] = useState<ProfileMode>('demo')
  const [memoryBusy, setMemoryBusy] = useState(false)
  const [memoryError, setMemoryError] = useState<string | null>(null)
  const [query, setQuery] = useState('')
  const [start, setStart] = useState<StartResponse | null>(null)
  const [session, setSession] = useState<SessionFile | null>(null)
  const [hypothesesCount, setHypothesesCount] = useState<HypothesesCount>(16)
  const [swarm, setSwarm] = useState<SwarmInitResponse | null>(null)
  const [answer, setAnswer] = useState<ProbeAnswerResponse | null>(null)
  const [busyBlock, setBusyBlock] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [errorDetails, setErrorDetails] = useState<string[]>([])
  const [errorDiagnostics, setErrorDiagnostics] = useState<string[]>([])

  useEffect(() => {
    setSettings(loadSettings())
    setHypothesesCount(loadHypothesesCount())
    // режим памяти восстанавливается до первого запроса: api проставляет его в каждый вызов
    setProfileModeState(setProfileMode(loadProfileMode()))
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

  /**
   * Агент 5: синхронизация памяти. Ошибку памяти не роняем в общий баннер —
   * она живёт в блоке «Синхронизация с памятью», досье при этом остаётся доступным.
   */
  const syncMemory = useCallback(
    async (snapshot: SessionFile, applyToState = true): Promise<SessionFile> => {
      setMemoryBusy(true)
      setMemoryError(null)
      try {
        const [response] = await Promise.all([
          api.consolidateMemory(snapshot.session_id, false, toRequestSettings(settings), snapshot),
          sleep(400),
        ])
        const merged: SessionFile = {
          ...snapshot,
          stage: response.stage,
          memory_consolidation: response.consolidation,
        }
        if (applyToState) setSession(merged)
        return merged
      } catch (unknown) {
        const message =
          unknown instanceof ApiError
            ? [unknown.message, ...unknown.details].filter(Boolean).join(' · ')
            : unknown instanceof Error
              ? unknown.message
              : 'не удалось обновить память'
        setMemoryError(message)
        return snapshot
      } finally {
        setMemoryBusy(false)
      }
    },
    [settings],
  )

  /** Агент 4: синтез досье сразу после остановки воронки, без ручного нажатия. */
  const runDossier = useCallback(
    async (snapshot: SessionFile) => {
      setBusy(true)
      setError(null)
      setStep('dossier_loading')
      try {
        const [response] = await Promise.all([
          api.generateDossier(snapshot.session_id, toRequestSettings(settings), snapshot),
          sleep(700),
        ])
        const withDossier: SessionFile = { ...snapshot, stage: response.stage, dossier: response.dossier }
        setSession(withDossier)
        setStep('dossier')
        // как только досье собрано — сразу фиксируем знания в профиле
        void syncMemory(withDossier)
      } catch (unknown) {
        // досье не собралось — не теряем итог Шага 2, показываем его с кнопкой повтора
        fail(unknown)
        setStep('diagnosis')
      } finally {
        setBusy(false)
      }
    },
    [fail, settings, syncMemory],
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
          profile_mode: start.profile_mode ?? profileMode,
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

  /** Ответ на зонд: бэкенд пересчитывает веса; на последнем зонде сразу собираем досье. */
  const handleProbeAnswer = async (payload: ProbeAnswerPayload) => {
    const sessionId = session?.session_id ?? swarm?.session_id
    if (!session || !sessionId) return
    setBusy(true)
    setError(null)
    try {
      const response = await api.answerProbe(sessionId, payload, toRequestSettings(settings), session)
      const merged: SessionFile = {
        ...session,
        stage: response.stage,
        hypotheses_count: response.hypotheses_count,
        hypotheses_swarm: response.hypotheses_swarm,
        current_probe: response.next_probe,
        diagnosis_summary: response.diagnosis_summary,
        probes_history: [...(session.probes_history ?? []), response.applied],
      }
      setAnswer(response)
      setSession(merged)
      setBusy(false)
      if (response.diagnosis_summary) {
        // сразу уводим с экрана зондов: next_probe уже null, показывать там нечего
        setStep('dossier_loading')
        await runDossier(merged)
      }
    } catch (unknown) {
      fail(unknown)
      setBusy(false)
    }
  }

  const handleDossierReact = async (blockId: string, action: DossierAction, note: string | null) => {
    if (!session) return
    setBusyBlock(blockId)
    setError(null)
    setErrorDetails([])
    setErrorDiagnostics([])
    try {
      const response = await api.reactDossier(
        session.session_id,
        blockId,
        action,
        note,
        toRequestSettings(settings),
        session,
      )
      setSession({ ...session, stage: response.stage, dossier: response.dossier })
    } catch (unknown) {
      fail(unknown)
    } finally {
      setBusyBlock(null)
    }
  }

  const handleCount = (next: HypothesesCount) => {
    setHypothesesCount(saveHypothesesCount(next))
  }

  /** Переключение памяти: демо-профиль ↔ чистый лист. Текущая сессия сбрасывается. */
  const handleProfileMode = (next: ProfileMode) => {
    if (next === profileMode) return
    setProfileModeState(setProfileMode(next))
    clearSessionState()
    setError(null)
    setErrorDetails([])
    setErrorDiagnostics([])
    api
      .health()
      .then(setHealth)
      .catch(() => setHealth(null))
  }

  const handleProfileReset = () => {
    // память сброшена: старые диффы и досье больше не соответствуют профилю
    clearSessionState()
    api
      .health()
      .then(setHealth)
      .catch(() => setHealth(null))
  }

  const handleSaveSettings = (next: LLMSettings) => {
    setSettings(saveSettings(next))
    setSettingsOpen(false)
  }

  const handleMemorySync = () => {
    if (session) void syncMemory(session)
  }

  /** Перед новой сессией догоняем память, если после досье появились реакции. */
  const reset = () => {
    const target = session
    const reactions = target?.dossier
      ? target.dossier.blocks.reduce(
          (total, block) => total + block.interactions.length + (block.feedback ? 1 : 0),
          0,
        )
      : 0
    const synced = target?.memory_consolidation?.synced_interactions_count ?? 0
    if (target?.dossier && reactions > synced) {
      // синк догоняет профиль на бэкенде, но состояние экрана уже сбрасываем в «вход»
      void syncMemory(target, false)
    }
    clearSessionState()
  }

  const clearSessionState = () => {
    setStart(null)
    setSession(null)
    setSwarm(null)
    setAnswer(null)
    setBusyBlock(null)
    setQuery('')
    setError(null)
    setErrorDetails([])
    setErrorDiagnostics([])
    setStep('input')
    setProfileOpen(false)
    setMemoryBusy(false)
    setMemoryError(null)
  }

  const activeStage =
    step === 'loading'
      ? 'calibrate'
      : step === 'synthesizing' || step === 'probes'
        ? 'swarm'
        : step === 'diagnosis'
          ? 'swarm'
          : step === 'dossier_loading'
            ? 'dossier'
            : step
  const activeIndex = STEPS.findIndex((item) => item.id === activeStage)
  const swarmLocked =
    step === 'synthesizing' ||
    step === 'probes' ||
    step === 'diagnosis' ||
    step === 'dossier_loading' ||
    step === 'dossier'

  const providerMeta = PROVIDERS[settings.provider]
  const envConfigured = catalog?.providers.find((item) => item.id === settings.provider)?.env_key_configured
  const keyReady = activeKey(settings).length > 0 || Boolean(envConfigured)
  const serverMock = health?.llm_mode === 'mock'

  const currentSwarm = answer?.hypotheses_swarm ?? swarm?.hypotheses_swarm ?? session?.hypotheses_swarm ?? []
  const currentProbe = answer?.next_probe ?? swarm?.probe ?? null
  const probesUsed = answer?.probes_used ?? swarm?.probes_used ?? session?.probes_history?.length ?? 0
  const activeCount = currentSwarm.filter((item) => item.status !== 'eliminated').length
  const dossier = session?.dossier ?? null
  const memory: MemoryConsolidation | null = session?.memory_consolidation ?? null
  const interactionCount = dossier
    ? dossier.blocks.reduce(
        (total, block) => total + block.interactions.length + (block.feedback ? 1 : 0),
        0,
      )
    : 0
  const unsyncedReactions = Math.max(0, interactionCount - (memory?.synced_interactions_count ?? 0))
  const diagnosis = answer?.diagnosis_summary ?? session?.diagnosis_summary ?? null
  const hypothesesTotal = swarm?.hypotheses_count ?? session?.hypotheses_count ?? hypothesesCount
  const wide = step === 'probes' || step === 'dossier'

  return (
    <div className="app">
      <div className="grid-bg" aria-hidden />

      <header className="topbar">
        <div className="brand">
          <div className="brand__mark">Р</div>
          <div className="brand__text">
            <span className="brand__name">РАЗБОР</span>
            <span className="brand__sub">
              {step === 'dossier' || step === 'dossier_loading'
                ? memory
                  ? 'stage 04 · memory'
                  : 'stage 03 · strategic dossier'
                : step === 'probes' || step === 'synthesizing' || step === 'diagnosis'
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
          <ModeSwitch mode={profileMode} busy={busy} onChange={handleProfileMode} />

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
            className="xray-button"
            onClick={() => setProfileOpen(true)}
            title="Рентген профиля: нюансы, паттерны, противоречия, слепые зоны"
            aria-haspopup="dialog"
          >
            <span className="xray-button__icon" aria-hidden>
              ◉
            </span>
            <span className="xray-button__label">рентген профиля</span>
          </button>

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

      <main className={`main${wide ? ' main--wide' : ''}`}>
        {step === 'input' && (
          <InputScreen
            health={health}
            busy={busy}
            initialQuery={query}
            profileMode={profileMode}
            onSwitchProfileMode={handleProfileMode}
            onSubmit={handleStart}
          />
        )}
        {step === 'loading' && <LoadingScreen query={query} />}
        {step === 'calibrate' && start && (
          <CalibrationScreen start={start} busy={busy} onSubmit={handleCalibrate} onSkip={handleSkip} />
        )}
        {step === 'synthesizing' && (
          <SynthesisScreen count={hypothesesCount} perSlice={perSlice(hypothesesCount)} />
        )}
        {step === 'dossier_loading' && <DossierLoadingScreen hypothesisCount={hypothesesTotal} />}

        {step === 'probes' && session && currentProbe && (
          <div className="split">
            <div className="split__main">
              <ProbeScreen
                session={session}
                probe={currentProbe}
                swarm={currentSwarm}
                hypothesesCount={hypothesesTotal}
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
              <RadarPanel swarm={currentSwarm} hypothesesCount={hypothesesTotal} probesUsed={probesUsed} />
            )}
          </div>
        )}

        {step === 'diagnosis' && diagnosis && (
          <div className="dossier-fallback">
            <div className="notice notice--error" role="alert">
              <div>
                <b>Досье не собралось.</b> Итог Шага 2 сохранён — можно повторить синтез, не проходя зонды заново.
              </div>
              <button
                type="button"
                className="btn btn--primary btn--small"
                disabled={busy || !session}
                onClick={() => session && runDossier(session)}
              >
                {busy ? 'собираю…' : 'собрать досье'}
              </button>
            </div>
            <DiagnosisScreen
              swarm={currentSwarm}
              summary={diagnosis}
              probes={session?.probes_history ?? []}
              hypothesesCount={hypothesesTotal}
              onReset={reset}
            />
          </div>
        )}

        {step === 'dossier' && session && dossier && diagnosis && (
          <div className="split">
            <div className="split__main">
              <DossierScreen
                dossier={dossier}
                summary={diagnosis}
                swarm={currentSwarm}
                probes={session.probes_history ?? []}
                hypothesesCount={hypothesesTotal}
                busyBlock={busyBlock}
                memory={memory}
                memoryUnsynced={unsyncedReactions}
                memoryBusy={memoryBusy}
                memoryError={memoryError}
                onReact={handleDossierReact}
                onMemorySync={handleMemorySync}
                onReset={reset}
              />
            </div>

            {currentSwarm.length > 0 && (
              <RadarPanel
                swarm={currentSwarm}
                hypothesesCount={hypothesesTotal}
                probesUsed={diagnosis.probes_used}
              />
            )}
          </div>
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
          {step === 'dossier'
            ? `досье · подтверждено ${dossier?.blocks.filter((block) => block.feedback === 'hit').length ?? 0} из ${
                dossier?.blocks.length ?? 5
              }`
            : step === 'probes' || step === 'diagnosis' || step === 'dossier_loading'
              ? `рой ${hypothesesTotal} · живых ${activeCount} · зондов ${probesUsed}`
              : `рой ${hypothesesCount} (${perSlice(hypothesesCount)} на срез)`}
        </span>
        <span className="statusbar__item statusbar__grow">
          {session ? `сохранено · ${session.stage}` : start ? start.stage : 'ожидание запроса'}
        </span>
        <span className="statusbar__item statusbar__kbd">ctrl + enter</span>
      </footer>

      <ProfileXray
        open={profileOpen}
        mode={profileMode}
        onClose={() => setProfileOpen(false)}
        onProfileReset={handleProfileReset}
      />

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
