import type { ProbeType, SwarmHypothesis, SwarmSlice, Verdict } from '../types'

/** Человеческие подписи шести категорий — одни для радара, зондов и итога. */
export const SLICE_ORDER: SwarmSlice[] = [
  'root_reframing',
  'economics_and_resources',
  'strategy_and_mechanics',
  'risk_and_constraints',
  'cognitive_trap',
  'hidden_payoff',
]

export const SLICE_LABELS: Record<SwarmSlice, string> = {
  root_reframing: 'Корень / смена рамки',
  economics_and_resources: 'Экономика и ресурсы',
  strategy_and_mechanics: 'Стратегия и механика',
  risk_and_constraints: 'Реальные риски и среда',
  cognitive_trap: 'Когнитивная петля',
  hidden_payoff: 'Скрытая выгода / перенос',
}

export const SLICE_SHORT: Record<SwarmSlice, string> = {
  root_reframing: 'корень',
  economics_and_resources: 'экономика',
  strategy_and_mechanics: 'стратегия',
  risk_and_constraints: 'риски',
  cognitive_trap: 'петля',
  hidden_payoff: 'выгода',
}

/** Старые имена срезов из localStorage/старых сессий: читаем без падения. */
export const LEGACY_SLICE_ALIASES: Record<string, SwarmSlice> = {
  root_anomaly_and_reframing: 'root_reframing',
  attribution_and_illusions: 'cognitive_trap',
  hidden_context_and_payoff: 'hidden_payoff',
  reality_and_resources: 'economics_and_resources',
}

export function normalizeSwarmSlice(value: unknown): SwarmSlice | null {
  const raw = String(value ?? '')
  if (raw in SLICE_LABELS) return raw as SwarmSlice
  return LEGACY_SLICE_ALIASES[raw] ?? null
}

/** Гипотезы из старого снимка сессии: неизвестные категории не ломают рендер, а отбрасываются. */
export function normalizeSwarmHypotheses<T extends { slice: string }>(
  items: T[],
): Array<Omit<T, 'slice'> & { slice: SwarmSlice }> {
  return items.flatMap((item) => {
    const slice = normalizeSwarmSlice(item.slice)
    return slice ? [{ ...item, slice }] : []
  })
}

export const PROBE_TYPE_LABELS: Record<ProbeType, string> = {
  provocation_cards: 'карточки',
  direct_fork: 'развилка',
  clarify_miss: 'уточнение',
}

export const VERDICT_LABELS: Record<Verdict, string> = {
  refute_hard: 'вообще мимо',
  refute_soft: 'частично мимо',
  neutral: 'без сигнала',
  support_soft: 'частично да',
  support_hard: 'попал в точку',
}

/** Вес в процентах с одним знаком: 0.1843 → 18.4 */
export function weightPercent(weight: number): string {
  return `${(weight * 100).toFixed(1)}%`
}

/** Дельта веса к предыдущему шагу: 0.184 → 0.211 даёт «+2.7%». */
export function weightDelta(weight: number, previous: number): string {
  const diff = (weight - previous) * 100
  const sign = diff > 0 ? '+' : diff < 0 ? '−' : ''
  return `${sign}${Math.abs(diff).toFixed(1)}%`
}

export function deltaTone(weight: number, previous: number): 'up' | 'down' | 'flat' {
  const diff = (weight - previous) * 100
  if (Math.abs(diff) < 0.05) return 'flat'
  return diff > 0 ? 'up' : 'down'
}

/** Порог «фактор подтверждён» — тот же, что в бэкенде (weight_engine.CONFIRMED_THRESHOLD). */
export const CONFIDENCE_CONFIRMED = 0.72
/** Порог отсечения — тот же, что в бэкенде (weight_engine.ELIMINATION_THRESHOLD). */
export const CONFIDENCE_ELIMINATED = 0.20

export type ConfidenceTone = 'confirmed' | 'active' | 'eliminated'

/** Тон уверенности: зелёный confirmed, серый active, перечёркнутый eliminated. */
export function confidenceTone(hypothesis: SwarmHypothesis): ConfidenceTone {
  if (hypothesis.status === 'eliminated') return 'eliminated'
  if (hypothesis.status === 'confirmed' || hypothesis.status === 'winner') return 'confirmed'
  if (hypothesis.weight >= CONFIDENCE_CONFIRMED) return 'confirmed'
  if (hypothesis.weight < CONFIDENCE_ELIMINATED) return 'eliminated'
  return 'active'
}

export const CONFIDENCE_TAG: Record<ConfidenceTone, string> = {
  confirmed: 'Confirmed',
  active: 'Active',
  eliminated: 'Eliminated',
}

export interface SliceStrength {
  maxConfidence: number
  confirmed: number
  living: number
}

/**
 * Сила среза: максимум уверенности и число подтверждённых факторов.
 * Уверенности независимы, поэтому несколько срезов могут быть сильными одновременно.
 */
export function sliceStrength(swarm: SwarmHypothesis[]): Record<SwarmSlice, SliceStrength> {
  const empty = (): SliceStrength => ({ maxConfidence: 0, confirmed: 0, living: 0 })
  const result = Object.fromEntries(SLICE_ORDER.map((slice) => [slice, empty()])) as Record<SwarmSlice, SliceStrength>
  for (const hypothesis of swarm) {
    const bucket = result[hypothesis.slice]
    if (!bucket || hypothesis.status === 'eliminated') continue
    bucket.living += 1
    bucket.maxConfidence = Math.max(bucket.maxConfidence, hypothesis.weight)
    if (hypothesis.status === 'confirmed' || hypothesis.status === 'winner') bucket.confirmed += 1
  }
  return result
}

/** Все подтверждённые факторы, сильные первыми. */
export function confirmedFactors(swarm: SwarmHypothesis[]): SwarmHypothesis[] {
  return swarm
    .filter((hypothesis) => hypothesis.status === 'confirmed' || hypothesis.status === 'winner')
    .sort((a, b) => b.weight - a.weight)
}
