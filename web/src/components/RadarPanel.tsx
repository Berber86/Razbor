import { useMemo, useState } from 'react'
import {
  CONFIDENCE_TAG,
  SLICE_LABELS,
  SLICE_ORDER,
  SLICE_SHORT,
  confidenceTone,
  deltaTone,
  sliceStrength,
  weightDelta,
  weightPercent,
} from '../lib/swarm-labels'
import type { ConstraintEntry, ResolvedAnomaly, StructuralAnomaly, SwarmHypothesis } from '../types'

interface Props {
  swarm: SwarmHypothesis[]
  hypothesesCount: number
  probesUsed: number
  /** Жёсткие факты: в рой не входят, это рамка, которую гипотезы не пересказывают. */
  verifiedConstraints?: ConstraintEntry[]
  /** Только открытые нестыковки: цель первого среза «корень / смена рамки». */
  structuralAnomalies?: StructuralAnomaly[]
  /** Уже вскрытые в парадоксах факты: показываем зелёной галочкой, а не как неизвестность. */
  resolvedAnomalies?: ResolvedAnomaly[]
  /** Радар можно свернуть целиком, чтобы отдать всю ширину зонду. */
  defaultOpen?: boolean
}

type Mode = 'slices' | 'top'

export function RadarPanel({
  swarm,
  hypothesesCount,
  probesUsed,
  verifiedConstraints = [],
  structuralAnomalies = [],
  resolvedAnomalies = [],
  defaultOpen = true,
}: Props) {
  const [mode, setMode] = useState<Mode>('slices')
  const [open, setOpen] = useState(defaultOpen)
  const [expanded, setExpanded] = useState<string | null>(null)

  const frame = useMemo(
    () => verifiedConstraints.filter((entry) => entry.answers.length > 0).slice(0, 4),
    [verifiedConstraints],
  )
  const active = useMemo(() => swarm.filter((h) => h.status !== 'eliminated'), [swarm])
  const confirmed = useMemo(() => swarm.filter((h) => h.status === 'confirmed' || h.status === 'winner'), [swarm])
  const leaders = useMemo(
    () =>
      [...active]
        .sort((a, b) => b.weight - a.weight)
        .slice(0, 3)
        .map((h) => h.id),
    [active],
  )

  const strength = useMemo(() => sliceStrength(swarm), [swarm])

  const groups = useMemo(
    () =>
      SLICE_ORDER.map((slice) => ({
        slice,
        items: swarm.filter((h) => h.slice === slice).sort((a, b) => b.weight - a.weight),
      })).filter((group) => group.items.length > 0),
    [swarm],
  )

  const top = useMemo(() => [...swarm].sort((a, b) => b.weight - a.weight), [swarm])

  const eliminated = swarm.length - active.length

  const row = (hypothesis: SwarmHypothesis) => {
    const tone = confidenceTone(hypothesis)
    const isOpen = expanded === hypothesis.id
    const lead = leaders.includes(hypothesis.id) && tone !== 'eliminated'
    const muted = deltaTone(hypothesis.weight, hypothesis.previous_weight)
    return (
      <li
        key={hypothesis.id}
        className={`radar__row${tone === 'eliminated' ? ' radar__row--out' : ''}${
          lead ? ' radar__row--lead' : ''
        }`}
      >
        <button
          type="button"
          className="radar__head"
          onClick={() => setExpanded(isOpen ? null : hypothesis.id)}
          aria-expanded={isOpen}
        >
          <span className="radar__id">{hypothesis.id}</span>
          <span className="radar__title">{hypothesis.title}</span>
          <span className={`radar__weight radar__weight--${tone}`}>{weightPercent(hypothesis.weight)}</span>
          <span className={`radar__delta radar__delta--${tone === 'eliminated' ? 'down' : muted}`}>
            {hypothesis.is_mutated && <span className="tag tag--new">NEW</span>}
            {tone === 'eliminated' ? 'вычеркнута' : weightDelta(hypothesis.weight, hypothesis.previous_weight)}
          </span>
        </button>
        <div className="radar__bar" aria-hidden>
          <span
            className={`radar__fill radar__fill--${tone}`}
            style={{ width: `${Math.min(100, hypothesis.weight * 100)}%` }}
          />
        </div>
        {isOpen && (
          <div className="radar__body">
            <p>{hypothesis.description}</p>
            <div className="radar__meta">
              <span className={`tag radar__slice-tag radar__slice-tag--${hypothesis.slice}`}>
                {SLICE_LABELS[hypothesis.slice]}
              </span>
              <span className={`tag radar__tag--${tone}`}>{CONFIDENCE_TAG[tone]}</span>
              {hypothesis.is_mutated && <span className="tag tag--new">NEW · из нового факта</span>}
              {hypothesis.profile_anchor && <span className="tag tag--dim">профиль: {hypothesis.profile_anchor}</span>}
            </div>
          </div>
        )}
      </li>
    )
  }

  return (
    <aside className={`radar${open ? '' : ' radar--closed'}`} aria-label="радар гипотез">
      <div className="radar__top">
        <div className="radar__label">
          <span className="dot dot--live" /> радар гипотез
        </div>
        <button type="button" className="radar__collapse" onClick={() => setOpen((v) => !v)}>
          {open ? 'свернуть' : 'развернуть'}
        </button>
      </div>

      {open && (
        <>
          <div className="radar__stats">
            <span>
              всего <b>{hypothesesCount}</b>
            </span>
            <span>
              подтверждено <b>{confirmed.length}</b>
            </span>
            <span>
              живых <b>{active.length}</b>
            </span>
            <span>
              вычеркнуто <b>{eliminated}</b>
            </span>
            <span>
              зондов <b>{probesUsed}</b>
            </span>
          </div>

          <div className="radar__toggle" role="tablist" aria-label="режим радара">
            <button
              type="button"
              role="tab"
              aria-selected={mode === 'slices'}
              className={`radar__tab${mode === 'slices' ? ' radar__tab--on' : ''}`}
              onClick={() => setMode('slices')}
            >
              по категориям
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={mode === 'top'}
              className={`radar__tab${mode === 'top' ? ' radar__tab--on' : ''}`}
              onClick={() => setMode('top')}
            >
              общий топ
            </button>
          </div>

          <div className="radar__scroll">
            {frame.length > 0 && (
              <section className="radar__frame" aria-label="рамка реальности">
                <div className="radar__frame-head">
                  <span>рамка реальности</span>
                  <b>100% факты</b>
                </div>
                <ul className="radar__frame-list">
                  {frame.map((entry) => (
                    <li key={entry.parameter_id}>
                      <span className="radar__frame-param">{entry.parameter}</span>
                      <span className="radar__frame-value">{entry.answers.join(' · ')}</span>
                    </li>
                  ))}
                </ul>
                <div className="radar__frame-note">в рой не входят: проверяются причины, а не факты</div>
                {structuralAnomalies.length > 0 && (
                  <div className="radar__anomalies">
                    <div className="radar__anomalies-head">открытые аномалии · цель среза «корень»</div>
                    <ul>
                      {structuralAnomalies.slice(0, 3).map((item) => (
                        <li key={item.id} title={item.why_it_matters}>
                          {item.anomaly}
                        </li>
                      ))}
                    </ul>
                  </div>
                )}
                {resolvedAnomalies.length > 0 && (
                  <div className="radar__anomalies radar__anomalies--resolved">
                    <div className="radar__anomalies-head">✓ вскрыто в парадоксах · факты</div>
                    <ul>
                      {resolvedAnomalies.slice(0, 3).map((item) => (
                        <li key={item.id} title={item.anomaly}>
                          {item.resolved_fact}
                        </li>
                      ))}
                    </ul>
                  </div>
                )}
              </section>
            )}

            {mode === 'slices' ? (
              groups.length > 0 ? (
                groups.map((group) => {
                  const power = strength[group.slice]
                  return (
                    <div key={group.slice} className="radar__group">
                      <div className="radar__group-head">
                        <span className="radar__group-name">
                          <span className={`slice-dot slice-dot--${group.slice}`} aria-hidden />
                          {SLICE_SHORT[group.slice]}
                        </span>
                        <span className="radar__group-strength">
                          {power.confirmed > 0 && <b>{power.confirmed} conf</b>}
                          <span>макс {Math.round(power.maxConfidence * 100)}%</span>
                        </span>
                      </div>
                      <ul className="radar__list">{group.items.map(row)}</ul>
                    </div>
                  )
                })
              ) : (
                <p className="radar__empty">Живых категорий нет: все версии вычеркнуты зондами.</p>
              )
            ) : (
              <ul className="radar__list">{top.map(row)}</ul>
            )}
          </div>
        </>
      )}
    </aside>
  )
}
