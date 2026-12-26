import { useEffect, useMemo, useState } from 'react'
import type { ParadoxAnswerPayload, ParadoxFunnel, ParadoxRound } from '../types'

interface Props {
  funnel: ParadoxFunnel
  busy: boolean
  error: string | null
  onSubmit: (answers: ParadoxAnswerPayload[], skipRemaining: boolean) => void
  onContinue: () => void
}

const ROUND_HINT: Record<1 | 2 | 3, string> = {
  1: 'Три нестыковки: экономика выживания, механика паузы и роли. Отмечай только то, что реально происходит.',
  2: 'Два узла: новый след из твоего свободного ответа и цена текущей конструкции.',
  3: 'Один корневой вопрос: что удерживает систему в текущем виде, даже когда цена видна.',
}

function currentRound(funnel: ParadoxFunnel): ParadoxRound | null {
  if (funnel.status === 'completed' || funnel.status === 'skipped' || funnel.status === 'pending') return null
  return funnel.rounds.find((item) => item.round_number === funnel.current_round) ?? funnel.rounds[funnel.rounds.length - 1] ?? null
}

export function ParadoxScreen({ funnel, busy, error, onSubmit, onContinue }: Props) {
  const round = currentRound(funnel)
  const [picked, setPicked] = useState<Record<string, string[]>>({})
  const [notes, setNotes] = useState<Record<string, string>>({})

  // новый раунд — чистые поля, но восстановленные ответы подтягиваем из сессии
  useEffect(() => {
    if (!round) return
    setPicked(Object.fromEntries(round.paradoxes.map((item) => [item.id, [...item.selected_options]])))
    setNotes(Object.fromEntries(round.paradoxes.map((item) => [item.id, item.free_text ?? ''])))
  }, [round?.round_number])

  const answered = useMemo(
    () => (round ? round.paradoxes.filter((item) => (picked[item.id]?.length ?? 0) > 0 || notes[item.id]?.trim()).length : 0),
    [round, picked, notes],
  )

  if (!round) {
    return (
      <section className="screen screen--paradox">
        <div className="screen__head">
          <span className="kicker">03 — парадоксы</span>
          <h1 className="screen__title">Воронка парадоксов закрыта</h1>
          <p className="screen__lede">
            {funnel.synthesized_truths.length > 0
              ? 'Вскрытые объяснения реальности зафиксированы и уйдут в рой гипотез, досье и память.'
              : 'Раунды пройдены, синтез истин сохранён в контексте сессии.'}
          </p>
        </div>

        {funnel.synthesized_truths.length > 0 && (
          <div className="paradox-truths">
            <div className="paradox-truths__label">
              <span className="dot dot--live" /> что вскрылось
            </div>
            <ul>
              {funnel.synthesized_truths.map((truth) => (
                <li key={truth}>{truth}</li>
              ))}
            </ul>
          </div>
        )}

        <div className="actionbar">
          <div className="actionbar__status">
            раундов пройдено: <b>{funnel.rounds.length}</b>
            {funnel.status === 'skipped' && <span className="actionbar__hint">воронка остановлена досрочно</span>}
          </div>
          <div className="actionbar__buttons">
            <button className="btn btn--primary" type="button" onClick={onContinue} disabled={busy}>
              {busy ? 'Сборка роя…' : 'К рою гипотез'} <span aria-hidden>→</span>
            </button>
          </div>
        </div>
        {error && <p className="error-line">{error}</p>}
      </section>
    )
  }

  const toggle = (paradoxId: string, option: string) => {
    if (busy) return
    setPicked((prev) => {
      const chosen = prev[paradoxId] ?? []
      return {
        ...prev,
        [paradoxId]: chosen.includes(option) ? chosen.filter((item) => item !== option) : [...chosen, option],
      }
    })
  }

  const submit = (skipRemaining: boolean) => {
    if (busy) return
    const answers: ParadoxAnswerPayload[] = round.paradoxes.map((item) => ({
      paradox_id: item.id,
      selected_options: picked[item.id] ?? [],
      free_text: (notes[item.id] ?? '').trim(),
    }))
    onSubmit(answers, skipRemaining)
  }

  const roundNumber = round.round_number
  const totalOptions = round.paradoxes.reduce((total, item) => total + item.options.length, 0)

  return (
    <section className="screen screen--paradox">
      <div className="screen__head">
        <div className="screen__title-row">
          <span className="kicker">03 — парадоксы</span>
          <span className="badge badge--ghost">воронка 3×5 → 2×4 → 1×3</span>
        </div>
        <div className="screen__title-row">
          <h1 className="screen__title">
            Раунд {roundNumber} из 3 <span className="probe__of">· {round.title}</span>
          </h1>
          <span className="probe__flow" aria-label={`раунд ${roundNumber} из 3`}>
            {[1, 2, 3].map((index) => (
              <span
                key={index}
                className={`probe__dot${index < roundNumber ? ' probe__dot--done' : ''}${
                  index === roundNumber ? ' probe__dot--now' : ''
                }`}
              />
            ))}
          </span>
        </div>
        <p className="screen__lede">{ROUND_HINT[roundNumber]}</p>
      </div>

      <div className="paradox-list">
        {round.paradoxes.map((paradox, index) => {
          const chosen = picked[paradox.id] ?? []
          return (
            <article key={paradox.id} className="paradox">
              <header className="paradox__head">
                <span className="paradox__index">{String(index + 1).padStart(2, '0')}</span>
                <h2 className="paradox__title">{paradox.title}</h2>
              </header>
              <p className="paradox__question">{paradox.question}</p>

              <div className="paradox__options" role="group" aria-label={paradox.title}>
                {paradox.options.map((option) => {
                  const on = chosen.includes(option)
                  return (
                    <button
                      key={option}
                      type="button"
                      className={`paradox__option${on ? ' paradox__option--on' : ''}`}
                      aria-pressed={on}
                      disabled={busy}
                      onClick={() => toggle(paradox.id, option)}
                    >
                      <span className="paradox__check" aria-hidden>
                        {on ? '■' : '□'}
                      </span>
                      <span>{option}</span>
                    </button>
                  )
                })}
              </div>

              <label className="paradox__free-label" htmlFor={`paradox-${paradox.id}`}>
                Свой ответ / уточнение <span>необязательно</span>
              </label>
              <textarea
                id={`paradox-${paradox.id}`}
                className="paradox__free"
                rows={2}
                maxLength={800}
                disabled={busy}
                placeholder="Если ни один механизм не подходит — напиши факт своими словами"
                value={notes[paradox.id] ?? ''}
                onChange={(event) => setNotes((prev) => ({ ...prev, [paradox.id]: event.target.value }))}
              />
            </article>
          )
        })}
      </div>

      <div className="actionbar">
        <div className="actionbar__status">
          раунд {roundNumber} / 3 · отмечено парадоксов: <b>{answered}</b> / {round.paradoxes.length}
          <span className="actionbar__hint">можно не выбирать ни одного · вариантов всего {totalOptions}</span>
        </div>
        <div className="actionbar__buttons">
          <button className="btn btn--ghost" type="button" disabled={busy} onClick={() => submit(true)}>
            {busy ? 'Синтез…' : 'Хватит, сразу к разбору'}
          </button>
          <button className="btn btn--primary" type="button" disabled={busy} onClick={() => submit(false)}>
            {busy ? 'Следующий раунд…' : roundNumber === 3 ? 'К рою гипотез' : 'Далее'}{' '}
            <span aria-hidden>→</span>
          </button>
        </div>
      </div>

      {error && <p className="error-line">{error}</p>}
    </section>
  )
}
