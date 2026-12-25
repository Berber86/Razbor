import type { HypothesesCount } from '../types'

/**
 * Размер роя гипотез хранится в localStorage, как и настройки LLM:
 * выбор пользователя переживает перезагрузку, а на бэкенд уходит вместе с запуском роя.
 */
export const SWARM_STORAGE_KEY = 'razbor.swarm-size.v1'

export const HYPOTHESES_OPTIONS: HypothesesCount[] = [8, 16, 32]
export const DEFAULT_HYPOTHESES_COUNT: HypothesesCount = 16

export const HYPOTHESES_HINT: Record<HypothesesCount, string> = {
  8: '2 гипотезы на срез · быстрее, грубее',
  16: '4 гипотезы на срез · рабочий баланс',
  32: '8 гипотез на срез · глубже, дольше',
}

function isCount(value: unknown): value is HypothesesCount {
  return value === 8 || value === 16 || value === 32
}

export function loadHypothesesCount(): HypothesesCount {
  try {
    const raw = window.localStorage.getItem(SWARM_STORAGE_KEY)
    if (!raw) return DEFAULT_HYPOTHESES_COUNT
    const parsed = Number.parseInt(raw, 10)
    return isCount(parsed) ? parsed : DEFAULT_HYPOTHESES_COUNT
  } catch {
    return DEFAULT_HYPOTHESES_COUNT
  }
}

export function saveHypothesesCount(value: HypothesesCount): HypothesesCount {
  try {
    window.localStorage.setItem(SWARM_STORAGE_KEY, String(value))
  } catch {
    // приватный режим браузера: молча живём без сохранения
  }
  return value
}

export function perSlice(count: HypothesesCount): number {
  return count / 4
}
