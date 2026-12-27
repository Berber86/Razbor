import type { LLMProviderId, LLMRequestSettings, LLMSettings, ProviderInfo, ProvidersCatalog } from '../types'

/**
 * Настройки LLM по образцу SEXTANT:
 *  · провайдер и модель выбираются в окне настроек;
 *  · ключи по провайдерам лежат в localStorage этого браузера — это первый источник;
 *  · пустой ключ не блокирует запрос: бэкенд возьмёт env-ключ провайдера (Vercel);
 *  · на бэкенд ключ уходит только вместе с LLM-запросом и никогда не сохраняется на диске.
 *
 * Каталог ниже — офлайн-зеркало backend/app/services/providers.py (он же источник
 * правды и отдаётся через GET /api/llm/providers). Нужен, чтобы окно настроек
 * открывалось мгновенно, даже если API ещё не ответил.
 */

export const SETTINGS_STORAGE_KEY = 'razbor.llm-settings.v1'

export const PROVIDERS: Record<
  LLMProviderId,
  { label: string; baseUrl: string; defaultModel: string; envKey: string }
> = {
  hydra: {
    label: 'Hydra AI',
    baseUrl: 'https://api.hydraai.ru/v1',
    defaultModel: 'pro/glm-5.3-flash',
    envKey: 'HYDRA_API_KEY',
  },
  openrouter: {
    label: 'OpenRouter',
    baseUrl: 'https://openrouter.ai/api/v1',
    defaultModel: 'nvidia/nemotron-3.5-super-vl:free',
    envKey: 'OPENROUTER_API_KEY',
  },
  routerai: {
    label: 'RouterAI',
    baseUrl: 'https://routerai.ru/api/v1',
    defaultModel: 'x-ai/grok-4.7',
    envKey: 'ROUTERAI_API_KEY',
  },
}

export const PROVIDER_IDS: LLMProviderId[] = ['hydra', 'openrouter', 'routerai']

/**
 * Серверный профиль: если в браузере нет ключа, запросы всегда идут на ключ
 * Гидры из env Vercel с этой моделью. Выбор в окне настроек начнёт действовать
 * только после ввода собственного ключа.
 */
export const SERVER_FALLBACK_PROVIDER: LLMProviderId = 'hydra'
export const SERVER_FALLBACK_MODEL = 'pro/glm-5.3-flash'

/** Актуальный каталог CAD (llm_parser.PROVIDERS_CATALOG) — офлайн-зеркало для первого рендера. */
export const MODEL_SUGGESTIONS: Record<LLMProviderId, string[]> = {
  hydra: [
    'grok-4.7', 'gpt-6-luna', 'claude-haiku-5.5',
    'minimax-m3.1-flash', 'pro/glm-5.3-flash', 'gpt-5.6-luna',
    'pro/deepseek-v4.1-flash-1017', 'gpt-5.4-nano', 'cheap/gpt-6.1-terra',
    'gemini-3.1-flash-lite', 'gpt-5-mini', 'gemini-3.5-flash-lite',
    'cheap/gpt-6.1-sol', 'gemini-3-flash', 'gemini-3.8-flash',
    'gpt-5.4-mini', 'gpt-6.1-terra', 'gpt-5.1',
    'gpt-6-sol', 'gpt-6.1-sol', 'gpt-6.2-sol',
    'claude-sonnet-5', 'claude-sonnet-5.5', 'gemini-3.1-pro',
    'gpt-5.6-terra', 'gpt-5.2', 'gpt-5.3-codex',
    'gpt-5.4', 'claude-opus-5.5', 'gpt-5.5',
    'gpt-5.6-sol', 'gpt-6.2-astra', 'gpt-6-astra',
  ],
  openrouter: [
    'nvidia/nemotron-3.5-super-vl:free', 'nvidia/nemotron-3-super-120b-a12b:free', 'nvidia/nemotron-3-nano-30b-a3b:free',
    'stepfun/step-3.5-flash:free', 'z-ai/glm-4.5-air:free', 'arcee-ai/trinity-large-preview:free',
    'mistralai/devstral-2512:free',
  ],
  routerai: [
    'x-ai/grok-4.7', 'x-ai/grok-4.6', 'typesafe/jev-1.14',
    'microsoft/microsoft-decision-1.1',
  ],
}

export const MODEL_PATTERN = /^[\w./:-]+$/

export const DEFAULT_SETTINGS: LLMSettings = {
  provider: 'hydra',
  model: SERVER_FALLBACK_MODEL,
  keys: { hydra: '', openrouter: '', routerai: '' },
}

function isProviderId(value: unknown): value is LLMProviderId {
  return typeof value === 'string' && PROVIDER_IDS.includes(value as LLMProviderId)
}

function normalize(raw: unknown): LLMSettings {
  const source = raw && typeof raw === 'object' ? (raw as Record<string, unknown>) : {}
  const rawKeys = source.keys && typeof source.keys === 'object' ? (source.keys as Record<string, unknown>) : {}
  const keys = { hydra: '', openrouter: '', routerai: '' } as Record<LLMProviderId, string>
  for (const id of PROVIDER_IDS) {
    const value = rawKeys[id]
    keys[id] = typeof value === 'string' ? value : ''
  }
  const provider = isProviderId(source.provider) ? source.provider : DEFAULT_SETTINGS.provider
  const model =
    typeof source.model === 'string' && source.model.trim() && MODEL_PATTERN.test(source.model.trim())
      ? source.model.trim()
      : PROVIDERS[provider].defaultModel
  return { provider, model, keys }
}

export function loadSettings(): LLMSettings {
  if (typeof window === 'undefined') return DEFAULT_SETTINGS
  try {
    const stored = window.localStorage.getItem(SETTINGS_STORAGE_KEY)
    if (!stored) return DEFAULT_SETTINGS
    return normalize(JSON.parse(stored))
  } catch {
    return DEFAULT_SETTINGS
  }
}

export function saveSettings(next: LLMSettings): LLMSettings {
  const normalized = normalize(next)
  if (typeof window !== 'undefined') {
    try {
      window.localStorage.setItem(SETTINGS_STORAGE_KEY, JSON.stringify(normalized))
    } catch {
      /* приватный режим/переполнение — настройки останутся в памяти на сессию */
    }
  }
  return normalized
}

export function activeKey(settings: LLMSettings): string {
  return (settings.keys[settings.provider] ?? '').trim()
}

export function hasAnyKey(settings: LLMSettings): boolean {
  return PROVIDER_IDS.some((id) => (settings.keys[id] ?? '').trim().length > 0)
}

export type ApiKeySource = 'browser' | 'server' | 'missing' | 'unknown'

/** Откуда возьмётся ключ: localStorage браузера → env сервера → нигде нет. */
export function apiKeySource(
  provider: LLMProviderId,
  settings: LLMSettings,
  catalog: ProvidersCatalog | null,
): ApiKeySource {
  if ((settings.keys[provider] ?? '').trim().length > 0) return 'browser'
  return serverKeySource(provider, catalog)
}

/** Статус только серверного ключа провайдера — без учёта localStorage. */
export function serverKeySource(provider: LLMProviderId, catalog: ProvidersCatalog | null): ApiKeySource {
  if (!catalog) return 'unknown'
  const serverInfo = catalog.providers.find((item) => item.id === provider)
  return serverInfo?.env_key_configured ? 'server' : 'missing'
}

/** Короткий адрес провайдера для карточек: api.hydraai.ru вместо полного URL. */
export function providerHost(provider: LLMProviderId): string {
  return PROVIDERS[provider].baseUrl.replace(/^https?:\/\//, '').replace(/\/.*$/, '')
}

/**
 * Payload для бэкенда: ключ только активного провайдера, только на время вызова.
 * Пустая строка — валидный сигнал «в localStorage ключа нет, бери env на сервере».
 */
export function toRequestSettings(settings: LLMSettings): LLMRequestSettings {
  const apiKey = activeKey(settings)
  if (!apiKey) {
    return { provider: SERVER_FALLBACK_PROVIDER, model: SERVER_FALLBACK_MODEL, api_key: '' }
  }
  return {
    provider: settings.provider,
    model: settings.model,
    api_key: apiKey,
  }
}

/** Что реально уйдёт в запросе: серверный профиль при пустом ключе браузера. */
export function effectiveLlm(settings: LLMSettings): {
  provider: LLMProviderId
  model: string
  keySource: 'browser' | 'server'
} {
  const apiKey = activeKey(settings)
  if (!apiKey) return { provider: SERVER_FALLBACK_PROVIDER, model: SERVER_FALLBACK_MODEL, keySource: 'server' }
  return { provider: settings.provider, model: settings.model, keySource: 'browser' }
}

/** Серверный каталог → подсказки моделей (если API ответил, приоритет у него). */
export function suggestionsFor(provider: LLMProviderId, catalog: ProvidersCatalog | null): string[] {
  const fromServer: ProviderInfo | undefined = catalog?.providers.find((item) => item.id === provider)
  const models = fromServer?.models?.filter(Boolean) ?? []
  const preferred = PROVIDERS[provider].defaultModel
  // Дефолтная модель всегда первая: список открывается с понятной рекомендации.
  const merged = new Set<string>([preferred, ...models, ...MODEL_SUGGESTIONS[provider]])
  return [...merged]
}
