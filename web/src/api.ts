import { loadProfileMode, saveProfileMode, type ProfileMode } from './lib/profile-mode'
import type {
  AssetCreatePayload,
  CalibratePayload,
  Health,
  HypothesesCount,
  LLMRequestSettings,
  DossierAction,
  DossierResponse,
  MemoryConsolidateResponse,
  NuanceCreatePayload,
  ParadoxAnswerPayload,
  ParadoxResponse,
  ProbeAnswerPayload,
  ProfileItemPatchPayload,
  ProfileItemResponse,
  ProfileView,
  ProbeAnswerResponse,
  ProvidersCatalog,
  RouteId,
  RoutesResponse,
  SessionFile,
  StartResponse,
  SwarmInitResponse,
} from './types'

const BASE = '/api'

// Продуктовый режим — личная память пользователя (fresh). Заголовок остаётся
// для совместимости API и всегда означает один и тот же профиль.
let activeProfileMode: ProfileMode = typeof window === 'undefined' ? 'fresh' : loadProfileMode()

// Память живёт в localStorage. Каждый запрос несёт её снимок, сервер ничего не хранит.
let activeProfile: ProfileView | null = null

export function setActiveProfile(profile: ProfileView | null): void {
  activeProfile = profile
}

export function getActiveProfile(): ProfileView | null {
  return activeProfile
}

export function setProfileMode(mode: ProfileMode): ProfileMode {
  activeProfileMode = saveProfileMode(mode)
  return activeProfileMode
}

export function getProfileMode(): ProfileMode {
  return activeProfileMode
}

export class ApiError extends Error {
  status: number
  details: string[]
  diagnostics: string[]

  constructor(message: string, status: number, details: string[] = [], diagnostics: string[] = []) {
    super(message)
    this.status = status
    this.details = details
    this.diagnostics = diagnostics
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  let nextInit = init
  const method = (init?.method ?? 'GET').toUpperCase()
  if (activeProfile && method !== 'GET') {
    let body: Record<string, unknown> = {}
    if (typeof init?.body === 'string' && init.body.trim()) {
      try {
        const parsed = JSON.parse(init.body) as unknown
        if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) body = parsed as Record<string, unknown>
      } catch {
        body = {}
      }
    }
    if (!('profile' in body)) body.profile = activeProfile
    nextInit = { ...init, body: JSON.stringify(body) }
  }

  let response: Response
  try {
    response = await fetch(`${BASE}${path}`, {
      ...nextInit,
      headers: {
        'Content-Type': 'application/json',
        'X-Razbor-Profile-Mode': activeProfileMode,
        ...(nextInit?.headers ?? {}),
      },
    })
  } catch {
    throw new ApiError('Сервер недоступен. Проверь, что uvicorn запущен на порту 8000.', 0)
  }

  const text = await response.text()
  const payload = text ? safeJson(text) : null

  if (!response.ok) {
    const detail = payload?.detail
    if (typeof detail === 'string') throw new ApiError(detail, response.status)
    if (detail && typeof detail === 'object') {
      // бэкенд отдаёт {message, diagnostics} для ошибок LLM и {message, errors} для калибровки
      const message = detail.message ?? 'Запрос отклонён валидацией.'
      const errors: string[] = Array.isArray(detail.errors) ? detail.errors : []
      const diagnostics: string[] = Array.isArray(detail.diagnostics) ? detail.diagnostics : []
      throw new ApiError(String(message), response.status, errors, diagnostics)
    }
    if (Array.isArray(detail)) {
      throw new ApiError(
        'Запрос не прошёл валидацию.',
        response.status,
        detail.map((item: { msg?: string; loc?: unknown[] }) => `${item.loc?.join('.') ?? ''}: ${item.msg ?? ''}`),
      )
    }
    throw new ApiError(`Ошибка ${response.status}`, response.status)
  }

  return payload as T
}

function safeJson(text: string): any {
  try {
    return JSON.parse(text)
  } catch {
    return null
  }
}

export const api = {
  health: () => request<Health>('/health'),
  providers: () => request<ProvidersCatalog>('/llm/providers'),
  startSession: (query: string, llm?: LLMRequestSettings) =>
    request<StartResponse>('/session/start', {
      method: 'POST',
      body: JSON.stringify(llm ? { query, llm } : { query }),
    }),
  calibrate: (sessionId: string, payload: CalibratePayload) =>
    request<SessionFile>(`/session/${sessionId}/calibrate`, {
      method: 'POST',
      body: JSON.stringify(payload),
    }),

  // ── Этап парадоксов ──
  initParadox: (sessionId: string, llm?: LLMRequestSettings, snapshot?: SessionFile) =>
    request<ParadoxResponse>(`/session/${sessionId}/paradox/init`, {
      method: 'POST',
      body: JSON.stringify({
        ...(llm ? { llm } : {}),
        ...(snapshot ? { session_snapshot: snapshot } : {}),
      }),
    }),

  submitParadox: (
    sessionId: string,
    answers: ParadoxAnswerPayload[],
    skipRemaining: boolean,
    llm?: LLMRequestSettings,
    snapshot?: SessionFile,
  ) =>
    request<ParadoxResponse>(`/session/${sessionId}/paradox/submit`, {
      method: 'POST',
      body: JSON.stringify({
        answers,
        skip_remaining: skipRemaining,
        ...(llm ? { llm } : {}),
        ...(snapshot ? { session_snapshot: snapshot } : {}),
      }),
    }),

  // ── Итерация 2 ──
  initSwarm: (
    sessionId: string,
    hypothesesCount: HypothesesCount,
    llm?: LLMRequestSettings,
    snapshot?: SessionFile,
  ) =>
    request<SwarmInitResponse>(`/session/${sessionId}/swarm/init`, {
      method: 'POST',
      body: JSON.stringify({
        hypotheses_count: hypothesesCount,
        ...(llm ? { llm } : {}),
        ...(snapshot ? { session_snapshot: snapshot } : {}),
      }),
    }),

  // ── Шаг 2/3: маршруты ──
  generateRoutes: (sessionId: string, llm?: LLMRequestSettings, snapshot?: SessionFile) =>
    request<RoutesResponse>(`/session/${sessionId}/routes/generate`, {
      method: 'POST',
      body: JSON.stringify({ ...(llm ? { llm } : {}), ...(snapshot ? { session_snapshot: snapshot } : {}) }),
    }),

  selectRoute: (
    sessionId: string,
    routeId: RouteId,
    userNote: string | null,
    llm?: LLMRequestSettings,
    snapshot?: SessionFile,
  ) =>
    request<RoutesResponse>(`/session/${sessionId}/routes/select`, {
      method: 'POST',
      body: JSON.stringify({
        route_id: routeId,
        ...(userNote ? { user_note: userNote } : {}),
        ...(llm ? { llm } : {}),
        ...(snapshot ? { session_snapshot: snapshot } : {}),
      }),
    }),

  // ── Итерация 3 ──
  generateDossier: (sessionId: string, llm?: LLMRequestSettings, snapshot?: SessionFile) =>
    request<DossierResponse>(`/session/${sessionId}/dossier/generate`, {
      method: 'POST',
      body: JSON.stringify({ ...(llm ? { llm } : {}), ...(snapshot ? { session_snapshot: snapshot } : {}) }),
    }),

  reactDossier: (
    sessionId: string,
    blockId: string,
    action: DossierAction,
    userNote: string | null,
    llm?: LLMRequestSettings,
    snapshot?: SessionFile,
  ) =>
    request<DossierResponse>(`/session/${sessionId}/dossier/block/${blockId}/react`, {
      method: 'POST',
      body: JSON.stringify({
        action,
        ...(userNote ? { user_note: userNote } : {}),
        ...(llm ? { llm } : {}),
        ...(snapshot ? { session_snapshot: snapshot } : {}),
      }),
    }),

  // ── Итерация 4: stateless-правки памяти ──
  createAsset: (payload: AssetCreatePayload) =>
    request<ProfileItemResponse>('/profile/assets', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),

  createNuance: (payload: NuanceCreatePayload & { expires_at?: string | null }) =>
    request<ProfileItemResponse>('/profile/nuances', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),

  patchProfileItem: (layer: string, itemId: string, payload: ProfileItemPatchPayload) =>
    request<ProfileItemResponse>(`/profile/${layer}/${itemId}`, {
      method: 'PATCH',
      body: JSON.stringify(payload),
    }),

  deleteProfileItem: (layer: string, itemId: string) =>
    request<ProfileItemResponse>(`/profile/${layer}/${itemId}`, { method: 'DELETE', body: JSON.stringify({}) }),

  consolidateMemory: (
    sessionId: string,
    force = false,
    llm?: LLMRequestSettings,
    snapshot?: SessionFile,
  ) =>
    request<MemoryConsolidateResponse>(`/session/${sessionId}/memory/consolidate`, {
      method: 'POST',
      body: JSON.stringify({
        force,
        ...(llm ? { llm } : {}),
        ...(snapshot ? { session_snapshot: snapshot } : {}),
      }),
    }),

  answerProbe: (
    sessionId: string,
    answer: ProbeAnswerPayload,
    llm?: LLMRequestSettings,
    snapshot?: SessionFile,
  ) =>
    request<ProbeAnswerResponse>(`/session/${sessionId}/probe`, {
      method: 'POST',
      body: JSON.stringify({ ...answer, ...(llm ? { llm } : {}), ...(snapshot ? { session_snapshot: snapshot } : {}) }),
    }),
}
