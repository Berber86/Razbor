import { useEffect, useMemo, useState } from 'react'
import { ContextPeek } from '../components/ContextPeek'
import { VERDICT_LABELS, weightDelta } from '../lib/swarm-labels'
import type { Probe, ProbeAnswerPayload, SessionFile, SwarmHypothesis, WeightUpdate } from '../types'

interface Props {
  session: SessionFile
  probe: Probe
  swarm: SwarmHypothesis[]
  hypothesesCount: number
  probesUsed: number
  minProbes: number
  maxProbes: number
  lastRead: string | null
  lastUpdates: WeightUpdate[]
  busy: boolean
  error: string | null
  onSubmit: (answer: ProbeAnswerPayload) => void
}

const MAX_PICK: Record<Probe['probe_type'], number> = {
  provocation_cards: 2,
  direct_fork: 1,
}

export function ProbeScreen({
  session,
  probe,
  swarm,
  hypothesesCount,
  probesUsed,
  minProbes,
  maxProbes,
  lastRead,
  lastUpdates,
  busy,
  error,
  onSubmit,
}: Props) {
  const [picked, setPicked] = useState<string[]>([])
  const [note, setNote] = useState('')

  // новый зонд — чистое поле выбора, чтобы старый клик не уехал в новый вопрос
  useEffect(() => {
    setPicked([])
    setNote('')
  }, [probe.step, probe.question])

  const maxPick = MAX_PICK[probe.probe_type] ?? 2
  const isFork = probe.probe_type === 'direct_fork'
  const alive = useMemo(() => swarm.filter((h) => h.status !== 'eliminated').length, [swarm])

  const toggle = (optionId: string) => {
    if (busy) return
    setPicked((prev) => {
      if (prev.includes(optionId)) return prev.filter((id) => id !== optionId)
      if (maxPick === 1) return [optionId]
      return prev.length >= maxPick ? [...prev.slice(1), optionId] : [...prev, optionId]
    })
  }

  const submit = (nothingFits: boolean) => {
    if (busy) return
    const text = note.trim()
    if (!nothingFits && picked.length === 0 && text.length === 0) return
    onSubmit({ option_ids: nothingFits ? [] : picked, free_text: text, nothing_fits: nothingFits })
  }

  const canSubmit = !busy && (picked.length > 0 || note.trim().length > 0)

  return (
    <section className="screen screen--probe">
      <div className="screen__head">
        <div className="screen__title-row">
          <span className="kicker">04 — воронка зондов</span>
          <span className="badge badge--ghost">живых гипотез: {alive}</span>
        </div>
        <div className="screen__title-row">
          <h1 className="screen__title">
            Зонд {probesUsed + 1} <span className="probe__of">из макс. {maxProbes}</span>
          </h1>
          <span className="probe__flow">
            {Array.from({ length: maxProbes }, (_, index) => (
              <span
                key={index}
                className={`probe__dot${index < probesUsed ? ' probe__dot--done' : ''}${
                  index === probesUsed ? ' probe__dot--now' : ''
                }`}
              />
            ))}
          </span>
        </div>
        <p className="screen__lede">
          Минимум {minProbes} зонда, максимум {maxProbes}. Каждый ответ пересчитывает веса {hypothesesCount} гипотез;
          проверяем только те, что ещё живы.
        </p>
      </div>

      <ContextPeek session={session} />

      {lastRead && (
        <div className="readback">
          <div className="readback__label">
            <span className="dot dot--live" /> агент 3 прочитал предыдущий ответ
          </div>
          <p className="readback__text">{lastRead}</p>
          {lastUpdates.length > 0 && (
            <ul className="readback__deltas">
              {lastUpdates.map((update) => (
                <li key={update.hypothesis_id}>
                  <span className="readback__id">{update.hypothesis_id}</span>
                  <span className={update.multiplier > 1 ? 'delta delta--up' : update.multiplier < 1 ? 'delta delta--down' : 'delta'}>
                    {weightDelta(update.weight_after, update.weight_before)}
                  </span>
                  <span className="readback__verdict">
                    {update.eliminated ? 'отсечена' : VERDICT_LABELS[update.verdict]}
                  </span>
                </li>
              ))}
            </ul>
          )}
        </div>
      )}

      <div className="probe">
        <p className="probe__question">{probe.question}</p>
        <p className="probe__why">{probe.why_this_split}</p>

        <div className={`probe__options${isFork ? ' probe__options--fork' : ''}`} role="group" aria-label="варианты ответа">
          {probe.options.map((option) => {
            const on = picked.includes(option.id)
            return (
              <button
                key={option.id}
                type="button"
                className={`probe__option${on ? ' probe__option--on' : ''}`}
                aria-pressed={on}
                disabled={busy}
                onClick={() => toggle(option.id)}
              >
                <span className="probe__check" aria-hidden>
                  {on ? '■' : '□'}
                </span>
                <span className="probe__label">{option.label}</span>
                <span className="probe__targets">{option.target_hypothesis_ids.join(' · ')}</span>
              </button>
            )
          })}
        </div>

        <p className="probe__hint">
          {isFork ? 'выберите одну кнопку — это бинарная развилка' : `можно выбрать 1–${maxPick} карточки`}
          {picked.length > 0 && ` · выбрано: ${picked.length}`}
        </p>

        <div className="probe__free">
          <input
            className="input"
            value={note}
            disabled={busy}
            placeholder="Всё не так / уточнить в 3 слова"
            onChange={(event) => setNote(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === 'Enter' && canSubmit) submit(false)
            }}
          />
          <button type="button" className="btn btn--ghost" disabled={busy} onClick={() => submit(true)}>
            всё мимо
          </button>
          <button type="button" className="btn btn--primary" disabled={!canSubmit} onClick={() => submit(false)}>
            {busy ? 'считаю веса…' : 'ответить'}
          </button>
        </div>

        {error && <p className="error-line">{error}</p>}
      </div>

      {probesUsed > 0 && (
        <div className="probe__logline">
          <span>пройдено зондов: {probesUsed}</span>
          <span>отвечено: {session.probes_history?.length ?? probesUsed}</span>
        </div>
      )}
    </section>
  )
}
