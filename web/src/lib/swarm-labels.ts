import type { SwarmHypothesis, SwarmSlice, Verdict } from '../types'

/** Человеческие подписи четырёх срезов — одни для радара, зондов и итога. */
export const SLICE_ORDER: SwarmSlice[] = [
  'root_anomaly_and_reframing',
  'strategy_and_mechanics',
  'attribution_and_illusions',
  'hidden_context_and_payoff',
]

export const SLICE_LABELS: Record<SwarmSlice, string> = {
  root_anomaly_and_reframing: 'Корень / Смена рамки',
  strategy_and_mechanics: 'Механика и стратегия',
  attribution_and_illusions: 'Искажения оценки',
  hidden_context_and_payoff: 'Скрытая выгода и перенос',
}

export const SLICE_SHORT: Record<SwarmSlice, string> = {
  root_anomaly_and_reframing: 'корень',
  strategy_and_mechanics: 'механика',
  attribution_and_illusions: 'оценка',
  hidden_context_and_payoff: 'скрытое',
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
export const CONFIDENCE_CONFIRMED = 0.68
/** Порог отсечения — тот же, что в бэкенде (weight_engine.ELIMINATION_THRESHOLD). */
export const CONFIDENCE_ELIMINATED = 0.15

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
