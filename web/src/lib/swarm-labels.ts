import type { SwarmSlice, Verdict } from '../types'

/** Человеческие подписи четырёх срезов — одни для радара, зондов и итога. */
export const SLICE_ORDER: SwarmSlice[] = [
  'reality_and_resources',
  'strategy_and_mechanics',
  'attribution_and_illusions',
  'hidden_context_and_payoff',
]

export const SLICE_LABELS: Record<SwarmSlice, string> = {
  reality_and_resources: 'Реальность и ресурсы',
  strategy_and_mechanics: 'Стратегия и механика',
  attribution_and_illusions: 'Атрибуция и иллюзии',
  hidden_context_and_payoff: 'Скрытый контекст и выгода',
}

export const SLICE_SHORT: Record<SwarmSlice, string> = {
  reality_and_resources: 'реальность',
  strategy_and_mechanics: 'стратегия',
  attribution_and_illusions: 'атрибуция',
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
