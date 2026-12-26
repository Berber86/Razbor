import type { HypothesesCount } from '../types'

/**
 * Размер роя гипотез хранится в localStorage, как и настройки LLM:
 * выбор пользователя переживает перезагрузку, а на бэкенд уходит вместе с запуском роя.
 */
export const SWARM_STORAGE_KEY = 'razbor.swarm-size.v1'

export const HYPOTHESES_OPTIONS: HypothesesCount[] = [6, 12, 18]
export const DEFAULT_HYPOTHESES_COUNT: HypothesesCount = 12

export const HYPOTHESES_HINT: Record<HypothesesCount, string> = {
  6: '1–2 зонда · быстрее, грубее',
  12: '2–3 зонда · рабочий баланс',
  18: '2–4 зонда · глубже, дольше',
}

function isCount(value: unknown): value is HypothesesCount {
  return value === 6 || value === 12 || value === 18
}

/**
 * Любое сохранённое значение → безопасный размер роя.
 * Старые 8/16/32 и мусор в localStorage не подставляются молча: фоллбек — 12.
 */
export function normalizeHypothesesCount(value: unknown): HypothesesCount {
  const parsed = typeof value === 'number' ? value : Number.parseInt(String(value ?? ''), 10)
  return isCount(parsed) ? parsed : DEFAULT_HYPOTHESES_COUNT
}

export function loadHypothesesCount(): HypothesesCount {
  try {
    const raw = window.localStorage.getItem(SWARM_STORAGE_KEY)
    if (!raw) return DEFAULT_HYPOTHESES_COUNT
    return normalizeHypothesesCount(raw)
  } catch {
    return DEFAULT_HYPOTHESES_COUNT
  }
}

export function saveHypothesesCount(value: HypothesesCount): HypothesesCount {
  const safe = normalizeHypothesesCount(value)
  try {
    window.localStorage.setItem(SWARM_STORAGE_KEY, String(safe))
  } catch {
    // приватный режим браузера: молча живём без сохранения
  }
  return safe
}
