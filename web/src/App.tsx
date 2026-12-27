import { useCallback, useEffect, useRef, useState } from 'react'
import { api, ApiError, getProfileMode, setProfileMode } from './api'
import { LlmSettingsDialog } from './components/LlmSettingsDialog'
import { ModeSwitch } from './components/ModeSwitch'
import { ProfileXray } from './components/ProfileXray'
import { RadarPanel } from './components/RadarPanel'
import { ResetDialog } from './components/ResetDialog'
import {
  DEFAULT_SETTINGS,
  PROVIDERS,
  apiKeySource,
  loadSettings,
  saveSettings,
  toRequestSettings,
} from './lib/llm-settings'
import { loadProfileMode, type ProfileMode } from './lib/profile-mode'
import {
  clearProfileMirror,
  loadProfileMirror,
  profileItemCount,
  saveProfileMirror,
} from './lib/profile-mirror'
import {
  clearStoredSession,
  isRestorableStep,
  loadStoredSession,
  reconcileStoredSession,
  saveStoredSession,
  stepFromSession,
} from './lib/session-store'
import {
  DEFAULT_HYPOTHESES_COUNT,
  HYPOTHESES_HINT,
  HYPOTHESES_OPTIONS,
  loadHypothesesCount,
  saveHypothesesCount,
} from './lib/swarm-settings'
import type {
  CalibratePayload,
  DossierAction,
  Health,
  HypothesesCount,
  LLMSettings,
  MemoryConsolidation,
  ParadoxAnswerPayload,
  ParadoxResponse,
  ProbeAnswerPayload,
  ProbeAnswerResponse,
  ProvidersCatalog,
  RouteId,
  SessionFile,
  StrategySpace,
  StartResponse,
  SwarmInitResponse,
} from './types'
import { CalibrationScreen } from './screens/CalibrationScreen'
import { DiagnosisScreen } from './screens/DiagnosisScreen'
import { DossierLoadingScreen } from './screens/DossierLoadingScreen'
import { DossierScreen } from './screens/DossierScreen'
import { InputScreen } from './screens/InputScreen'
import { LoadingScreen } from './screens/LoadingScreen'
import { ParadoxScreen } from './screens/ParadoxScreen'
import { ProbeScreen } from './screens/ProbeScreen'
import { RoutesLoadingScreen } from './screens/RoutesLoadingScreen'
import { RoutesScreen } from './screens/RoutesScreen'
import { SynthesisScreen } from './screens/SynthesisScreen'

type Step =
  | 'input'
  | 'loading'
  | 'calibrate'
  | 'paradox'
  | 'synthesizing'
  | 'probes'
  | 'diagnosis'
  | 'routes'
  | 'routes_loading'
  | 'dossier_loading'
  | 'dossier'

const STEPS = [
  { id: 'input', label: 'вход' },
  { id: 'calibrate', label: 'калибровка' },
  { id: 'paradox', label: 'парадоксы' },
  { id: 'swarm', label: 'рой' },
  { id: 'routes', label: 'маршруты' },
  { id: 'dossier', label: 'досье' },
] as const

const STEP_TITLES: Record<Step, string> = {
  input: 'вход',
  loading: 'сборка контекста',
  calibrate: 'калибровка',
  paradox: 'парадоксы',
  synthesizing: 'синтез гипотез',
  probes: 'зонды',
  diagnosis: 'итог диагностики',
  routes: 'маршруты',
  routes_loading: 'сборка маршрутов',
  dossier_loading: 'сборка досье',
  dossier: 'досье',
}

const stepTitle = (step: Step) => STEP_TITLES[step]

const sleep = (ms: number) => new Promise((resolve) => window.setTimeout(resolve, ms))

/** Сколько записей памяти сервер отдаёт для режима: этим проверяем, потерян ли профиль. */
function memoryItems(health: Health | null, mode: ProfileMode): number {
  const state = health?.profile_modes?.[mode]
  return (
    (state?.traits_count ?? 0) +
    (state?.current_facts_count ?? 0) +
    (state?.blind_spots_count ?? 0) +
    (state?.assets_count ?? 0)
  )
}

export default function App() {
  // черновик сессии из этого браузера: F5 не должен отбрасывать на Шаг 1
  const [restored] = useState(() => reconcileStoredSession(loadStoredSession()))
  const [step, setStep] = useState<Step>(restored?.step ?? 'input')
  const [health, setHealth] = useState<Health | null>(null)
  const [catalog, setCatalog] = useState<ProvidersCatalog | null>(null)
  const [settings, setSettings] = useState<LLMSettings>(DEFAULT_SETTINGS)
  const [settingsOpen, setSettingsOpen] = useState(false)
  const [profileOpen, setProfileOpen] = useState(false)
  const [profileMode, setProfileModeState] = useState<ProfileMode>('demo')
  const [memoryBusy, setMemoryBusy] = useState(false)
  const [memoryError, setMemoryError] = useState<string | null>(null)
  const [query, setQuery] = useState(restored?.query ?? '')
  const [start, setStart] = useState<StartResponse | null>(restored?.start ?? null)
  const [session, setSession] = useState<SessionFile | null>(restored?.session ?? null)
  const [resetOpen, setResetOpen] = useState(false)
  const [restoredNotice, setRestoredNotice] = useState(Boolean(restored && restored.step !== 'input'))
  const [memoryNotice, setMemoryNotice] = useState<string | null>(null)
  const [hypothesesCount, setHypothesesCount] = useState<HypothesesCount>(DEFAULT_HYPOTHESES_COUNT)
  const [swarm, setSwarm] = useState<SwarmInitResponse | null>(null)
  const [answer, setAnswer] = useState<ProbeAnswerResponse | null>(null)
  const [busyBlock, setBusyBlock] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [errorDetails, setErrorDetails] = useState<string[]>([])
  const [errorDiagnostics, setErrorDiagnostics] = useState<string[]>([])
  // Один и тот же промис восстановления: старт сессии обязан дождаться импорта зеркала,
  // иначе сервер холодным стартом отдаст пустой профиль и накопленная память «потеряется».
  const hydrationRef = useRef<{ mode: ProfileMode; promise: Promise<void> } | null>(null)

  /** Свежий профиль → зеркало в браузере: при холодном старте инстанса память вернём сами. */
  const refreshProfileMirror = useCallback(async () => {
    const mode = getProfileMode()
    try {
      const view = await api.getProfile()
      if (profileItemCount(view) > 0) saveProfileMirror(mode, view)
      else clearProfileMirror(mode)
    } catch {
      // профиль недоступен — зеркало не трогаем, чтобы не стереть последнюю копию
    }
  }, [])

  /** health + возврат памяти из браузерного зеркала, если сервер стартовал с пустым профилем. */
  const hydrateMemory = useCallback(
    async (mode: ProfileMode) => {
      let current = await api.health().catch(() => null)
      if (current && memoryItems(current, mode) === 0) {
        const mirror = loadProfileMirror(mode)
        if (mirror && profileItemCount(mirror.profile) > 0) {
          try {
            const response = await api.importProfile(mirror.profile, mode)
            if (response.imported) {
              setMemoryNotice(
                `Память из прошлых сессий восстановлена: ${profileItemCount(response.profile)} записей. ` +
                  'Сервер потерял профиль при холодном старте — данные вернул этот браузер.',
              )
              current = await api.health().catch(() => current)
            }
          } catch {
            // импорт не критичен: продолжаем с тем, что реально есть на сервере
          }
        }
      }
      setHealth(current)
      if (current) void refreshProfileMirror()
    },
    [refreshProfileMirror],
  )

  const ensureMemoryHydrated = useCallback(
    (mode: ProfileMode): Promise<void> => {
      const current = hydrationRef.current
      if (current && current.mode === mode) return current.promise
      const promise = hydrateMemory(mode)
      hydrationRef.current = { mode, promise }
      return promise
    },
    [hydrateMemory],
  )

  useEffect(() => {
    setSettings(loadSettings())
    setHypothesesCount(loadHypothesesCount())
    // режим памяти восстанавливается до первого запроса: api проставляет его в каждый вызов
    const mode = setProfileMode(loadProfileMode())
    setProfileModeState(mode)
    void ensureMemoryHydrated(mode)
    api
      .providers()
      .then(setCatalog)
      .catch(() => setCatalog(null))
  }, [ensureMemoryHydrated])

  useEffect(() => {
    window.scrollTo({ top: 0, behavior: 'smooth' })
  }, [step])

  // Прогресс и данные сессии переживают F5: снимок пишется в localStorage на каждом переходе.
  // Промежуточные экраны («сборка…») не сохраняем — шаг выводим из самих данных.
  useEffect(() => {
    if (!start && !session && !query.trim()) {
      clearStoredSession()
      return
    }
    const snapshotStep = isRestorableStep(step) ? step : stepFromSession(session)
    saveStoredSession({ step: snapshotStep, query, start, session })
  }, [step, query, start, session])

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
    // новый разбор не должен наследовать снимок прошлой сессии в localStorage
    setStart(null)
    setSession(null)
    setSwarm(null)
    setAnswer(null)
    setQuery(text)
    setRestoredNotice(false)
    setStep('loading')
    try {
      // Жёсткий барьер: сначала профиль на сервере (включая импорт зеркала), только потом сессия.
      await ensureMemoryHydrated(profileMode)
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

  /** Этап парадоксов: Агент Paradox_Investigator строит Раунд 1 сразу после калибровки. */
  const startParadox = useCallback(
    async (snapshot: SessionFile) => {
      setBusy(true)
      setError(null)
      setErrorDetails([])
      setErrorDiagnostics([])
      setStep('paradox')
      try {
        const [response] = await Promise.all([
          api.initParadox(snapshot.session_id, toRequestSettings(settings), snapshot),
          sleep(450),
        ])
        setSession({
          ...snapshot,
          stage: response.stage,
          paradox_funnel: response.funnel,
        })
      } catch (unknown) {
        fail(unknown)
      } finally {
        setBusy(false)
      }
    },
    [fail, settings],
  )

  /** Запуск Агента 2 сразу после воронки: «Синтез N гипотез…» без ручного шага. */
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
        setStep(snapshot.paradox_funnel ? 'paradox' : 'calibrate')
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
        if (applyToState) {
          setSession(merged)
          void refreshProfileMirror()
        }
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
    [refreshProfileMirror, settings],
  )

  /** Агент 6: пространство решений сразу после остановки воронки. */
  const runRoutes = useCallback(
    async (snapshot: SessionFile) => {
      setBusy(true)
      setError(null)
      setStep('routes_loading')
      try {
        const [response] = await Promise.all([
          api.generateRoutes(snapshot.session_id, toRequestSettings(settings), snapshot),
          sleep(500),
        ])
        const merged: SessionFile = {
          ...snapshot,
          stage: response.stage,
          strategy_space: response.strategy_space,
        }
        setSession(merged)
        setStep('routes')
      } catch (unknown) {
        // маршруты не собрались — не проваливаемся в досье и не подменяем их заглушкой
        fail(unknown)
        setStep('routes')
      } finally {
        setBusy(false)
      }
    },
    [fail, settings],
  )

  /** Агент 4: досье строится только под выбранный маршрут, без автозапуска до выбора. */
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
        // досье не собралось — не теряем выбранный маршрут, показываем его с кнопкой повтора
        fail(unknown)
        setStep(snapshot.strategy_space?.selected_route_id ? 'routes' : 'diagnosis')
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
      await startParadox(response)
    } catch (unknown) {
      fail(unknown)
      setBusy(false)
    }
  }

  const handleSkip = () => handleCalibrate({ selected_chips: {}, optional_answers: {}, skipped: true })

  /** Ответы на раунд парадоксов: следующий раунд или синтез истин и автоматический рой. */
  const handleParadoxSubmit = async (answers: ParadoxAnswerPayload[], skipRemaining: boolean) => {
    if (!session) return
    setBusy(true)
    setError(null)
    setErrorDetails([])
    setErrorDiagnostics([])
    try {
      const response: ParadoxResponse = await api.submitParadox(
        session.session_id,
        answers,
        skipRemaining,
        toRequestSettings(settings),
        session,
      )
      const merged: SessionFile = {
        ...session,
        stage: response.stage,
        paradox_funnel: response.funnel,
      }
      setSession(merged)
      setBusy(false)
      if (response.completed) {
        // Финальный контекст обновился на сервере: забираем его, чтобы досье и радар видели
        // закрытые аномалии, а не снимок до синтеза. Сетевой сбой не должен ломать переход к рою.
        let completedSession = merged
        try {
          completedSession = await api.getSession(session.session_id)
          setSession(completedSession)
        } catch {
          // остаёмся на локальном снимке: воронка уже содержит resolved_anomalies
        }
        setStep('synthesizing')
        await runSwarm(completedSession, hypothesesCount)
      } else {
        setStep('paradox')
      }
    } catch (unknown) {
      fail(unknown)
      setBusy(false)
    }
  }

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
        setStep('routes_loading')
        await runRoutes(merged)
      }
    } catch (unknown) {
      fail(unknown)
      setBusy(false)
    }
  }

  /** Выбор маршрута фиксируется на сервере до синтеза: досье не маскирует развилку. */
  const handleRouteSelect = async (routeId: RouteId, note: string | null) => {
    if (!session) return
    setBusy(true)
    setError(null)
    setErrorDetails([])
    setErrorDiagnostics([])
    try {
      const response = await api.selectRoute(
        session.session_id,
        routeId,
        note,
        toRequestSettings(settings),
        session,
      )
      const merged: SessionFile = {
        ...session,
        stage: response.stage,
        strategy_space: response.strategy_space,
      }
      setSession(merged)
      setBusy(false)
      await runDossier(merged)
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
    setMemoryNotice(null)
    // Новый режим — новый профиль: старый промис восстановления к нему не относится.
    hydrationRef.current = null
    void ensureMemoryHydrated(next)
  }

  const handleProfileReset = () => {
    // память сброшена: старые диффы и досье больше не соответствуют профилю
    clearSessionState()
    clearProfileMirror(profileMode)
    setMemoryNotice(null)
    api
      .health()
      .then(setHealth)
      .catch(() => setHealth(null))
  }

  /** Принудительный сброс из диалога: только сессия, память профиля остаётся. */
  const handleClearSession = () => {
    setResetOpen(false)
    reset()
  }

  /** Принудительный сброс всего: сессия и накопленная память профиля. */
  const handleClearAll = async () => {
    setResetOpen(false)
    // без догоняющего синка: он бы записал старые реакции в профиль сразу после сброса
    clearSessionState()
    clearProfileMirror(profileMode)
    setMemoryNotice(null)
    try {
      await api.resetProfile()
    } catch (unknown) {
      fail(unknown)
    }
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
    clearStoredSession()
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
      : step === 'paradox'
        ? 'paradox'
        : step === 'synthesizing' || step === 'probes'
          ? 'swarm'
          : step === 'diagnosis'
            ? 'swarm'
            : step === 'routes' || step === 'routes_loading'
              ? 'routes'
              : step === 'dossier_loading'
                ? 'dossier'
                : step
  const activeIndex = STEPS.findIndex((item) => item.id === activeStage)
  const swarmLocked =
    step === 'synthesizing' ||
    step === 'probes' ||
    step === 'diagnosis' ||
    step === 'routes' ||
    step === 'routes_loading' ||
    step === 'dossier_loading' ||
    step === 'dossier'

  const providerMeta = PROVIDERS[settings.provider]
  const keySource = apiKeySource(settings.provider, settings, catalog)
  const keyReady = keySource === 'browser' || keySource === 'server'
  const keySourceLabel =
    keySource === 'browser'
      ? 'ключ в браузере'
      : keySource === 'server'
        ? 'ключ на сервере'
        : keySource === 'unknown'
          ? 'проверяем ключ'
          : 'ключа нет'
  const serverMock = health?.llm_mode === 'mock'

  const currentSwarm = answer?.hypotheses_swarm ?? swarm?.hypotheses_swarm ?? session?.hypotheses_swarm ?? []
  const currentProbe = answer?.next_probe ?? swarm?.probe ?? session?.current_probe ?? null
  const probesUsed = answer?.probes_used ?? swarm?.probes_used ?? session?.probes_history?.length ?? 0
  const activeCount = currentSwarm.filter((item) => item.status !== 'eliminated').length
  // Рамка реальности: новые сессии отдают verified_constraints, восстановленные — считаем из confirmed.
  const verifiedFrame =
    session?.final_context_payload?.verified_constraints ??
    (session?.final_context_payload?.confirmed_constraints ?? []).filter((entry) => entry.answered)
  const resolvedAnomalies =
    session?.paradox_funnel?.resolved_anomalies ?? session?.final_context_payload?.resolved_anomalies ?? []
  const resolvedAnomalyIds = new Set(resolvedAnomalies.map((item) => item.id))
  // В радаре только открытые пробелы: закрытые в парадоксах факты не должны выглядеть неизвестностью.
  const structuralAnomalies = (session?.final_context_payload?.structural_anomalies ?? []).filter(
    (item) => !resolvedAnomalyIds.has(item.id),
  )
  const dossier = session?.dossier ?? null
  const strategySpace: StrategySpace | null = session?.strategy_space ?? null
  const memory: MemoryConsolidation | null = session?.memory_consolidation ?? null
  const interactionCount = dossier
    ? dossier.blocks.reduce(
        (total, block) => total + block.interactions.length + (block.feedback ? 1 : 0),
        0,
      )
    : 0
  const unsyncedReactions = Math.max(0, interactionCount - (memory?.synced_interactions_count ?? 0))
  const diagnosis = answer?.diagnosis_summary ?? session?.diagnosis_summary ?? null
  const hypothesesTotal = swarm?.hypotheses_swarm?.length || session?.hypotheses_swarm?.length || swarm?.hypotheses_count || session?.hypotheses_count || hypothesesCount
  const wide = step === 'probes' || step === 'routes' || step === 'routes_loading' || step === 'dossier'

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
                  ? 'stage 06 · memory'
                  : 'stage 06 · strategic dossier'
                : step === 'routes' || step === 'routes_loading'
                  ? 'stage 05 · solution space'
                  : step === 'probes' || step === 'synthesizing' || step === 'diagnosis'
                    ? `stage 04 · swarm ${hypothesesCount}`
                    : step === 'paradox'
                      ? 'stage 03 · paradox funnel'
                      : step === 'calibrate' || step === 'loading'
                        ? 'stage 02 · calibration'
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
            <span className="swarm-pick__hint">{HYPOTHESES_HINT[hypothesesCount]}</span>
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
            onClick={() => setResetOpen(true)}
            title="Принудительный сброс: очистить сессию или стереть всё вместе с памятью"
            aria-haspopup="dialog"
          >
            <span className="xray-button__icon" aria-hidden>
              ⟲
            </span>
            <span className="xray-button__label">сброс</span>
          </button>

          <button
            className="xray-button"
            onClick={() => setProfileOpen(true)}
            title="Рентген профиля: реальность, паттерны, противоречия, слепые зоны, активы"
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

      {memoryNotice && (
        <div className="notice notice--restore">
          <div>
            <b>Память на месте.</b> {memoryNotice}
          </div>
          <div className="notice__actions">
            <button className="btn btn--ghost btn--small" onClick={() => setMemoryNotice(null)}>
              скрыть
            </button>
          </div>
        </div>
      )}

      {restoredNotice && step !== 'input' && (
        <div className="notice notice--restore">
          <div>
            <b>Сессия восстановлена после перезагрузки.</b> Продолжаем с шага «{stepTitle(step)}» — прогресс
            сессии и память профиля на месте. Новый разбор — кнопка «сброс» в шапке.
          </div>
          <div className="notice__actions">
            <button className="btn btn--ghost btn--small" onClick={() => setRestoredNotice(false)}>
              скрыть
            </button>
            <button className="btn btn--ghost btn--small" onClick={() => setResetOpen(true)}>
              сбросить
            </button>
          </div>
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
        {step === 'paradox' && session && (
          session.paradox_funnel ? (
            <ParadoxScreen
              funnel={session.paradox_funnel}
              busy={busy}
              error={error}
              onSubmit={handleParadoxSubmit}
              onContinue={() => runSwarm(session, hypothesesCount)}
            />
          ) : (
            <section className="screen screen--paradox">
              <div className="screen__head">
                <span className="kicker">03 — парадоксы</span>
                <h1 className="screen__title">Воронка не запустилась</h1>
                <p className="screen__lede">
                  Контекст калибровки сохранён. Запусти этап ещё раз — он обязателен перед роем гипотез.
                </p>
              </div>
              <div className="actionbar">
                <div className="actionbar__status">рой ещё не собран</div>
                <div className="actionbar__buttons">
                  <button
                    className="btn btn--primary"
                    type="button"
                    disabled={busy}
                    onClick={() => startParadox(session)}
                  >
                    {busy ? 'Запуск…' : 'Запустить парадоксы'} <span aria-hidden>→</span>
                  </button>
                </div>
              </div>
            </section>
          )
        )}
        {step === 'synthesizing' && (
          <SynthesisScreen count={hypothesesCount} />
        )}
        {step === 'routes_loading' && <RoutesLoadingScreen />}
        {step === 'dossier_loading' && <DossierLoadingScreen hypothesisCount={hypothesesTotal} />}

        {step === 'routes' && session && diagnosis && (
          <RoutesScreen
            space={strategySpace}
            diagnosis={diagnosis}
            busy={busy}
            onGenerate={() => runRoutes(session)}
            onSelect={handleRouteSelect}
          />
        )}

        {step === 'probes' && session && currentProbe && (
          <div className="split">
            <div className="split__main">
              <ProbeScreen
                session={session}
                probe={currentProbe}
                swarm={currentSwarm}
                hypothesesCount={hypothesesTotal}
                probesUsed={probesUsed}
                minProbes={answer?.min_probes ?? swarm?.min_probes ?? health?.probe_limits?.[hypothesesTotal]?.[0] ?? 1}
                maxProbes={answer?.max_probes ?? swarm?.max_probes ?? health?.probe_limits?.[hypothesesTotal]?.[1] ?? 3}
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
                hypothesesCount={hypothesesTotal}
                probesUsed={probesUsed}
                verifiedConstraints={verifiedFrame}
                structuralAnomalies={structuralAnomalies}
                resolvedAnomalies={resolvedAnomalies}
              />
            )}
          </div>
        )}

        {step === 'diagnosis' && diagnosis && (
          <div className="dossier-fallback">
            <div className="notice notice--error" role="alert">
              <div>
                <b>Досье не собралось.</b> Итог диагностики сохранён — маршруты и зонды не нужно проходить заново.
              </div>
              <button
                type="button"
                className="btn btn--primary btn--small"
                disabled={busy || !session}
                onClick={() => session && runDossier(session)}
              >
                {busy ? 'собираю…' : 'повторить сборку досье'}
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
                paradoxFunnel={session.paradox_funnel}
                strategySpace={strategySpace}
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
                verifiedConstraints={verifiedFrame}
                structuralAnomalies={structuralAnomalies}
                resolvedAnomalies={resolvedAnomalies}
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
          llm {providerMeta.label} / {settings.model} · {keySourceLabel}
        </span>
        <span className="statusbar__item statusbar__swarm">
          {step === 'dossier'
            ? `досье · маршрут ${strategySpace?.selected_route_id ?? '—'} · подтверждено ${
                dossier?.blocks.filter((block) => block.feedback === 'hit').length ?? 0
              } из ${dossier?.blocks.length ?? 0}`
            : step === 'routes' || step === 'routes_loading'
              ? `маршруты · ${strategySpace?.routes.length ?? 0} · ${
                  strategySpace?.selected_route_id ? `выбран ${strategySpace.selected_route_id}` : 'выбор впереди'
                }`
              : step === 'paradox'
              ? session?.paradox_funnel
                ? `парадоксы · раунд ${session.paradox_funnel.current_round} из 3 · истин ${session.paradox_funnel.synthesized_truths.length}`
                : 'парадоксы · ожидание запуска'
              : step === 'probes' || step === 'diagnosis' || step === 'dossier_loading'
                ? `рой ${hypothesesTotal} · живых ${activeCount} · зондов ${probesUsed}`
                : `рой ${hypothesesCount} · без квот по категориям`}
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

      <ResetDialog
        open={resetOpen}
        busy={busy}
        profileMode={profileMode}
        onClose={() => setResetOpen(false)}
        onClearSession={handleClearSession}
        onClearAll={handleClearAll}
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
