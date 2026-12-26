import type { ProfileMode, ProfileView } from '../types'

/**
 * Зеркало памяти профиля в браузере. На serverless профиль живёт в /tmp и умирает
 * вместе с инстансом; снимок в localStorage позволяет вернуть его при следующем старте.
 */
export interface ProfileMirror {
  version: 1
  saved_at: string
  profile: ProfileView
}

const key = (mode: ProfileMode) => `razbor.profile.mirror.v1.${mode}`

function storage(): Storage | null {
  try {
    if (typeof window === 'undefined' || !window.localStorage) return null
    return window.localStorage
  } catch {
    return null
  }
}

/** Сколько живых записей в памяти: черты, факты, противоречия и слепые зоны. */
export function profileItemCount(profile: ProfileView | null | undefined): number {
  if (!profile) return 0
  return (
    (profile.traits_and_cognitive?.length ?? 0) +
    (profile.life_nuances?.length ?? 0) +
    (profile.contradictions_and_defenses?.length ?? 0) +
    (profile.blind_spots?.length ?? 0)
  )
}

export function loadProfileMirror(mode: ProfileMode): ProfileMirror | null {
  const store = storage()
  if (!store) return null
  try {
    const raw = store.getItem(key(mode))
    if (!raw) return null
    const parsed = JSON.parse(raw) as Partial<ProfileMirror>
    if (parsed.version !== 1 || !parsed.profile) return null
    return { version: 1, saved_at: parsed.saved_at ?? '', profile: parsed.profile }
  } catch {
    return null
  }
}

export function saveProfileMirror(mode: ProfileMode, profile: ProfileView): void {
  const store = storage()
  if (!store) return
  const payload: ProfileMirror = { version: 1, saved_at: new Date().toISOString(), profile }
  try {
    store.setItem(key(mode), JSON.stringify(payload))
  } catch {
    // квота закончилась — зеркало не критично для текущей сессии
  }
}

export function clearProfileMirror(mode: ProfileMode): void {
  const store = storage()
  if (!store) return
  try {
    store.removeItem(key(mode))
  } catch {
    // игнорируем
  }
}
