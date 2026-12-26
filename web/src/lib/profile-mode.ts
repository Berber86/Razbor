/**
 * Режим памяти: демонстрационный профиль с тестовыми фактами или чистый лист нового пользователя.
 * Выбор живёт в localStorage и уходит на бэкенд заголовком X-Razbor-Profile-Mode.
 */
import type { ProfileMode } from '../types'

export type { ProfileMode }

export const PROFILE_MODE_KEY = 'razbor.profile-mode.v1'

export const PROFILE_MODE_OPTIONS: {
  id: ProfileMode
  short: string
  label: string
  hint: string
}[] = [
  {
    id: 'demo',
    short: 'демо',
    label: 'демо-профиль',
    hint: 'Тестовый пользователь u_test_001: чужие факты, ипотека, сгоревший оффер, мать в Твери.',
  },
  {
    id: 'fresh',
    short: 'чистый',
    label: 'чистый лист',
    hint: 'Память пуста: агенты не знают о вас ничего, все факты появятся только из ваших сессий.',
  },
]

export function normalizeProfileMode(raw: string | null | undefined): ProfileMode {
  return raw === 'fresh' ? 'fresh' : 'demo'
}

export function loadProfileMode(): ProfileMode {
  try {
    return normalizeProfileMode(window.localStorage.getItem(PROFILE_MODE_KEY))
  } catch {
    return 'demo'
  }
}

export function saveProfileMode(mode: ProfileMode): ProfileMode {
  const normalized = normalizeProfileMode(mode)
  try {
    window.localStorage.setItem(PROFILE_MODE_KEY, normalized)
  } catch {
    /* приватный режим: остаёмся на дефолте */
  }
  return normalized
}

export function profileModeMeta(mode: ProfileMode) {
  return PROFILE_MODE_OPTIONS.find((item) => item.id === mode) ?? PROFILE_MODE_OPTIONS[0]
}
