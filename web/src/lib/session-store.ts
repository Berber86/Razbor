import type { SessionFile, StartResponse } from '../types'

/**
 * Локальный черновик сессии: обновление страницы не должно отбрасывать человека
 * на Шаг 1. Хранится только в браузере — на сервере сессия может не пережить
 * холодный старт (Vercel /tmp), поэтому снимок и есть источник восстановления.
 */
export type RestorableStep = 'input' | 'calibrate' | 'paradox' | 'probes' | 'diagnosis' | 'dossier'

export interface StoredSession {
  version: 1
  saved_at: string
  step: RestorableStep
  query: string
  start: StartResponse | null
  session: SessionFile | null
}

const STORAGE_KEY = 'razbor.session.v1'
const SESSION_STEPS: RestorableStep[] = ['input', 'calibrate', 'paradox', 'probes', 'diagnosis', 'dossier']

function storage(): Storage | null {
  try {
    if (typeof window === 'undefined' || !window.localStorage) return null
    return window.localStorage
  } catch {
    return null
  }
}

/** Какие экраны можно восстановить: промежуточные анимации («сборка…») не сохраняем. */
export function isRestorableStep(step: string): step is RestorableStep {
  return SESSION_STEPS.includes(step as RestorableStep)
}

/**
 * Экран по состоянию сессии. Один источник правды — данные, а не номер шага:
 * так восстановление не врёт, если предыдущая вкладка умерла посреди перехода.
 */
export function stepFromSession(session: SessionFile | null, fallback: RestorableStep = 'input'): RestorableStep {
  if (!session) return 'input'
  // досье без итога шага 2 не отрисуется: экран требует оба блока
  if (session.dossier && session.dossier.blocks.length > 0 && session.diagnosis_summary) return 'dossier'
  if (session.diagnosis_summary) return 'diagnosis'
  if (session.current_probe && (session.hypotheses_swarm?.length ?? 0) > 0) return 'probes'
  const funnel = session.paradox_funnel
  if (funnel && funnel.status !== 'pending') return 'paradox'
  if (session.calibration_schema) return 'calibrate'
  return fallback
}

export function loadStoredSession(): StoredSession | null {
  const store = storage()
  if (!store) return null
  try {
    const raw = store.getItem(STORAGE_KEY)
    if (!raw) return null
    const parsed = JSON.parse(raw) as Partial<StoredSession>
    if (parsed.version !== 1) return null
    const session = parsed.session ?? null
    const step = isRestorableStep(String(parsed.step)) ? (parsed.step as RestorableStep) : stepFromSession(session)
    return {
      version: 1,
      saved_at: typeof parsed.saved_at === 'string' ? parsed.saved_at : new Date().toISOString(),
      step,
      query: typeof parsed.query === 'string' ? parsed.query : '',
      start: parsed.start ?? null,
      session,
    }
  } catch {
    return null
  }
}

export function saveStoredSession(state: {
  step: RestorableStep
  query: string
  start: StartResponse | null
  session: SessionFile | null
}): void {
  const store = storage()
  if (!store) return
  const payload: StoredSession = {
    version: 1,
    saved_at: new Date().toISOString(),
    step: state.step,
    query: state.query,
    start: state.start,
    session: state.session,
  }
  try {
    store.setItem(STORAGE_KEY, JSON.stringify(payload))
  } catch {
    // переполнение квоты не должно ломать сессию: просто не сохраняем черновик
  }
}

/**
 * Доверие снимку с проверкой: шаг не может ссылаться на данные, которых нет.
 * Возвращает null, если восстанавливать нечего.
 */
export function reconcileStoredSession(stored: StoredSession | null): StoredSession | null {
  if (!stored) return null
  const { start, session } = stored
  let step: RestorableStep = stored.step

  if (step === 'paradox' && !session?.paradox_funnel) step = stepFromSession(session)
  if (step === 'probes' && !(session?.current_probe && (session.hypotheses_swarm?.length ?? 0) > 0)) {
    step = stepFromSession(session)
  }
  if (step === 'diagnosis' && !session?.diagnosis_summary) step = stepFromSession(session)
  if (step === 'dossier' && !(session?.dossier?.blocks.length && session.diagnosis_summary)) {
    step = stepFromSession(session)
  }
  if (step === 'calibrate' && !start) step = stepFromSession(session)

  if (step === 'input' && !start && !session && !stored.query.trim()) return null
  return { ...stored, step }
}

export function clearStoredSession(): void {
  const store = storage()
  if (!store) return
  try {
    store.removeItem(STORAGE_KEY)
  } catch {
    // игнорируем: очистка не критична
  }
}
