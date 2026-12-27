/**
 * Продукт работает только с личной памятью пользователя. Демо-профиль и
 * переключатель режимов убраны из интерфейса: чистый профиль — единственный
 * режим, который видит человек.
 */
import type { ProfileMode } from '../types'

export type { ProfileMode }

export const USER_PROFILE_MODE: ProfileMode = 'fresh'

export function loadProfileMode(): ProfileMode {
  return USER_PROFILE_MODE
}

export function saveProfileMode(_mode: ProfileMode): ProfileMode {
  return USER_PROFILE_MODE
}
