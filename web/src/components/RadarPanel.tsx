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
import type { SwarmHypothesis } from '../types'

interface Props {
  swarm: SwarmHypothesis[]
  hypothesesCount: number
  probesUsed: number
  /** Радар можно свернуть целиком, чтобы отдать всю ширину зонду. */
  defaultOpen?: boolean
}

type Mode = 'slices' | 'top'

export function RadarPanel({ swarm, hypothesesCount, probesUsed, defaultOpen = true }: Props) {
  const [mode, setMode] = useState<Mode>('slices')
  const [open, setOpen] = useState(defaultOpen)
  const [expanded, setExpanded] = useState<string | null>(null)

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
      })),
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
              <span className="tag tag--dim">{SLICE_LABELS[hypothesis.slice]}</span>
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
              по срезам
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
            {mode === 'slices' ? (
              groups.map((group) => {
                const power = strength[group.slice]
                return (
                  <div key={group.slice} className="radar__group">
                    <div className="radar__group-head">
                      <span>{SLICE_SHORT[group.slice]}</span>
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
              <ul className="radar__list">{top.map(row)}</ul>
            )}
          </div>
        </>
      )}
    </aside>
  )
}
