import type { ProfileMode, ProfileView } from '../types'

/**
 * Личная память пользователя. Единственное место хранения — localStorage этого браузера.
 * Сервер не хранит профиль, не пишет его в /tmp и не отдаёт чужие данные.
 */
const VERSION = 2
const key = (mode: ProfileMode) => `razbor.profile.v${VERSION}.${mode}`
const legacyMirrorKey = (mode: ProfileMode) => `razbor.profile.mirror.v1.${mode}`
const SCHEMA_VERSION = '1.1.0'

function storage(): Storage | null {
  try {
    if (typeof window === 'undefined' || !window.localStorage) return null
    return window.localStorage
  } catch {
    return null
  }
}

function randomId(): string {
  const cryptoApi = typeof crypto !== 'undefined' ? crypto : null
  if (cryptoApi?.getRandomValues) {
    const bytes = cryptoApi.getRandomValues(new Uint8Array(6))
    return Array.from(bytes, (byte) => byte.toString(16).padStart(2, '0')).join('')
  }
  return Math.random().toString(16).slice(2, 14).padEnd(12, '0')
}

export function emptyProfile(mode: ProfileMode): ProfileView {
  return {
    schema_version: SCHEMA_VERSION,
    mode,
    user_id: `u_local_${randomId()}`,
    updated_at: new Date().toISOString(),
    note: 'Личная память в этом браузере: сервер не хранит и не видит её.',
    traits_and_cognitive: [],
    life_nuances: [],
    contradictions_and_defenses: [],
    blind_spots: [],
    assets_and_superpowers: [],
    deleted_items: [],
  }
}

function normalize(raw: unknown, mode: ProfileMode): ProfileView | null {
  if (!raw || typeof raw !== 'object') return null
  const candidate = raw as Partial<ProfileView>
  if (!candidate.user_id || !Array.isArray(candidate.traits_and_cognitive)) return null
  return {
    schema_version: candidate.schema_version ?? SCHEMA_VERSION,
    mode: candidate.mode === 'demo' ? 'demo' : mode,
    user_id: candidate.user_id,
    updated_at: candidate.updated_at ?? null,
    note: candidate.note ?? null,
    traits_and_cognitive: candidate.traits_and_cognitive ?? [],
    life_nuances: candidate.life_nuances ?? [],
    contradictions_and_defenses: candidate.contradictions_and_defenses ?? [],
    blind_spots: candidate.blind_spots ?? [],
    assets_and_superpowers: candidate.assets_and_superpowers ?? [],
    deleted_items: candidate.deleted_items ?? [],
  }
}

export function loadProfile(mode: ProfileMode): ProfileView {
  const store = storage()
  if (!store) return emptyProfile(mode)
  try {
    const raw = store.getItem(key(mode))
    if (raw) {
      const parsed = normalize(JSON.parse(raw), mode)
      if (parsed) return parsed
    }
    // Миграция старого зеркала v1: память пользователя не должна пропасть.
    const legacy = store.getItem(legacyMirrorKey(mode))
    if (legacy) {
      const parsed = JSON.parse(legacy) as { profile?: unknown }
      const migrated = normalize(parsed.profile, mode)
      if (migrated) {
        saveProfile(mode, migrated)
        return migrated
      }
    }
  } catch {
    // битое значение не должно блокировать вход: начинаем с пустой личной памяти
  }
  const fresh = emptyProfile(mode)
  saveProfile(mode, fresh)
  return fresh
}

export function saveProfile(mode: ProfileMode, profile: ProfileView): ProfileView {
  const store = storage()
  if (!store) return profile
  const next: ProfileView = { ...profile, mode, updated_at: profile.updated_at ?? new Date().toISOString() }
  try {
    store.setItem(key(mode), JSON.stringify(next))
  } catch {
    // квота закончилась — текущая сессия продолжит работать, но память не сохранится
  }
  return next
}

export function clearProfile(mode: ProfileMode): ProfileView {
  const store = storage()
  const fresh = emptyProfile(mode)
  if (!store) return fresh
  try {
    store.removeItem(key(mode))
    store.removeItem(legacyMirrorKey(mode))
  } catch {
    // игнорируем
  }
  saveProfile(mode, fresh)
  return fresh
}

/** Сколько записей в памяти: все пять слоёв, без служебных tombstone. */
export function profileItemCount(profile: ProfileView | null | undefined): number {
  if (!profile) return 0
  return (
    (profile.traits_and_cognitive?.length ?? 0) +
    (profile.life_nuances?.length ?? 0) +
    (profile.contradictions_and_defenses?.length ?? 0) +
    (profile.blind_spots?.length ?? 0) +
    (profile.assets_and_superpowers?.length ?? 0)
  )
}

export interface ProfileStats {
  traits: number
  facts: number
  currentFacts: number
  contradictions: number
  blindSpots: number
  assets: number
  total: number
}

export function profileStats(profile: ProfileView | null | undefined): ProfileStats {
  if (!profile) {
    return { traits: 0, facts: 0, currentFacts: 0, contradictions: 0, blindSpots: 0, assets: 0, total: 0 }
  }
  const currentFacts = profile.life_nuances.filter((item) => !item.is_expired).length
  return {
    traits: profile.traits_and_cognitive.length,
    facts: profile.life_nuances.length,
    currentFacts,
    contradictions: profile.contradictions_and_defenses.length,
    blindSpots: profile.blind_spots.length,
    assets: profile.assets_and_superpowers.length,
    total: profileItemCount(profile),
  }
}
