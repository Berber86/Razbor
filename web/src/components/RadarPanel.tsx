import { useMemo, useState } from 'react'
import { SLICE_LABELS, SLICE_ORDER, SLICE_SHORT, deltaTone, weightDelta, weightPercent } from '../lib/swarm-labels'
import type { SwarmHypothesis } from '../types'

interface Props {
  swarm: SwarmHypothesis[]
  hypothesesCount: number
  probesUsed: number
  /** Радар можно свернуть целиком, чтобы отдать всю ширину зонду. */
  defaultOpen?: boolean
}

type Mode = 'slices' | 'top'

const MAX_BAR = 55

export function RadarPanel({ swarm, hypothesesCount, probesUsed, defaultOpen = true }: Props) {
  const [mode, setMode] = useState<Mode>('slices')
  const [open, setOpen] = useState(defaultOpen)
  const [expanded, setExpanded] = useState<string | null>(null)

  const active = useMemo(() => swarm.filter((h) => h.status !== 'eliminated'), [swarm])
  const leaders = useMemo(
    () =>
      [...active]
        .sort((a, b) => b.weight - a.weight)
        .slice(0, 3)
        .map((h) => h.id),
    [active],
  )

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
    const tone = deltaTone(hypothesis.weight, hypothesis.previous_weight)
    const isOpen = expanded === hypothesis.id
    const lead = leaders.includes(hypothesis.id) && hypothesis.status !== 'eliminated'
    return (
      <li
        key={hypothesis.id}
        className={`radar__row${hypothesis.status === 'eliminated' ? ' radar__row--out' : ''}${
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
          <span className={`radar__weight${lead ? ' radar__weight--lead' : ''}`}>
            {weightPercent(hypothesis.weight)}
          </span>
          <span className={`radar__delta radar__delta--${hypothesis.status === 'eliminated' ? 'down' : tone}`}>
            {hypothesis.status === 'eliminated' ? 'вычеркнута' : weightDelta(hypothesis.weight, hypothesis.previous_weight)}
          </span>
        </button>
        <div className="radar__bar" aria-hidden>
          <span
            className={`radar__fill${lead ? ' radar__fill--lead' : ''}`}
            style={{ width: `${Math.min(100, (hypothesis.weight / MAX_BAR) * 100)}%` }}
          />
        </div>
        {isOpen && (
          <div className="radar__body">
            <p>{hypothesis.description}</p>
            <div className="radar__meta">
              <span className="tag tag--dim">{SLICE_LABELS[hypothesis.slice]}</span>
              {hypothesis.profile_anchor && <span className="tag tag--dim">профиль: {hypothesis.profile_anchor}</span>}
              {hypothesis.status === 'eliminated' && <span className="tag tag--warn">отсечена</span>}
              {hypothesis.status === 'winner' && <span className="tag tag--good">выжила</span>}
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
              groups.map((group) => (
                <div key={group.slice} className="radar__group">
                  <div className="radar__group-head">
                    <span>{SLICE_SHORT[group.slice]}</span>
                    <span className="radar__group-count">{group.items.length}</span>
                  </div>
                  <ul className="radar__list">{group.items.map(row)}</ul>
                </div>
              ))
            ) : (
              <ul className="radar__list">{top.map(row)}</ul>
            )}
          </div>
        </>
      )}
    </aside>
  )
}
