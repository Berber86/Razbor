import { useMemo, useState } from 'react'
import type { CalibratePayload, ChipGroup, StartResponse } from '../types'

interface Props {
  start: StartResponse
  busy: boolean
  onSubmit: (payload: CalibratePayload) => void
  onSkip: () => void
}

const URGENCY_LABEL: Record<string, string> = {
  low: 'срок не задан',
  medium: 'срок размыт',
  high: 'срок — недели',
  critical: 'срок — дни',
}

export function CalibrationScreen({ start, busy, onSubmit, onSkip }: Props) {
  const { calibration_schema: schema, initial_extraction: extraction } = start
  const [selected, setSelected] = useState<Record<string, string[]>>({})
  const [answers, setAnswers] = useState<Record<string, string>>({})

  const answeredGroups = useMemo(
    () => Object.values(selected).filter((ids) => ids.length > 0).length,
    [selected],
  )
  const totalGroups = schema.chip_groups.length
  const knownFacts = extraction.known_from_profile.slice(0, 4)

  const toggleChip = (group: ChipGroup, optionId: string) => {
    setSelected((prev) => {
      const current = prev[group.id] ?? []
      if (group.mode === 'single') {
        return { ...prev, [group.id]: current.includes(optionId) ? [] : [optionId] }
      }
      return {
        ...prev,
        [group.id]: current.includes(optionId)
          ? current.filter((id) => id !== optionId)
          : [...current, optionId],
      }
    })
  }

  const submit = () => {
    if (busy) return
    const cleanedAnswers = Object.fromEntries(
      Object.entries(answers)
        .map(([key, value]) => [key, value.trim()])
        .filter(([, value]) => value.length > 0),
    )
    onSubmit({ selected_chips: selected, optional_answers: cleanedAnswers, skipped: false })
  }

  return (
    <section className="screen screen--calibrate">
      <div className="screen__head">
        <span className="kicker">02 — калибровка</span>
        <div className="screen__title-row">
          <h1 className="screen__title">Уточнение поля боя</h1>
          <span className="badge badge--ghost">можно пропустить</span>
        </div>
        <p className="screen__lede">{schema.intro}</p>
      </div>

      <div className="agent-read">
        <div className="agent-read__label">
          <span className="dot dot--live" /> агент 1 прочитал так
        </div>
        <p className="agent-read__text">{extraction.situation_oneline}</p>
        <div className="tag-row">
          <span className="tag">{extraction.domain}</span>
          <span className="tag tag--warn">{URGENCY_LABEL[extraction.urgency] ?? extraction.urgency}</span>
          {extraction.domain_tags.map((tag) => (
            <span key={tag} className="tag tag--dim">
              {tag}
            </span>
          ))}
        </div>
      </div>

      {knownFacts.length > 0 && (
        <div className="known">
          <div className="known__head">
            <span>уже в профиле</span>
            <span className="known__note">не переспрашиваю</span>
          </div>
          <ul className="known__list">
            {knownFacts.map((fact) => (
              <li key={`${fact.source_layer}-${fact.source_id}`} className={fact.stale ? 'known__item known__item--stale' : 'known__item'}>
                <span className="known__id">{fact.source_id}</span>
                <span className="known__fact">{fact.fact}</span>
                {fact.stale && <span className="known__flag">срок истёк — проверь</span>}
              </li>
            ))}
          </ul>
        </div>
      )}

      <div className="groups">
        {schema.chip_groups.map((group, index) => {
          const chosen = selected[group.id] ?? []
          return (
            <fieldset key={group.id} className="group">
              <legend className="group__legend">
                <span className="group__index">{String(index + 1).padStart(2, '0')}</span>
                <span className="group__parameter">{group.parameter}</span>
                <span className="group__mode">{group.mode === 'multi' ? 'несколько' : 'один'}</span>
              </legend>
              <p className="group__why">{group.why_it_matters}</p>
              <div className="chips">
                {group.options.map((option) => {
                  const active = chosen.includes(option.id)
                  return (
                    <button
                      key={option.id}
                      type="button"
                      className={active ? 'chip chip--active' : 'chip'}
                      aria-pressed={active}
                      onClick={() => toggleChip(group, option.id)}
                    >
                      <span className="chip__check" aria-hidden>
                        {active ? '✓' : '+'}
                      </span>
                      {option.label}
                    </button>
                  )
                })}
              </div>
            </fieldset>
          )
        })}
      </div>

      <div className="open-questions">
        {schema.optional_questions.map((question, index) => (
          <div key={question.id} className="question">
            <div className="question__head">
              <span className="question__index">зонд {String(index + 1).padStart(2, '0')}</span>
              <span className="question__optional">необязательно</span>
            </div>
            <label className="question__text" htmlFor={`q-${question.id}`}>
              {question.question}
            </label>
            <p className="question__probe">{question.why_this_stings}</p>
            <textarea
              id={`q-${question.id}`}
              className="question__input"
              rows={2}
              maxLength={600}
              placeholder={question.placeholder}
              value={answers[question.id] ?? ''}
              onChange={(event) =>
                setAnswers((prev) => ({ ...prev, [question.id]: event.target.value }))
              }
            />
          </div>
        ))}
      </div>

      <div className="actionbar">
        <div className="actionbar__status">
          отмечено параметров: <b>{answeredGroups}</b> / {totalGroups}
          {answeredGroups === 0 && <span className="actionbar__hint">можно ответить ни на что</span>}
        </div>
        <div className="actionbar__buttons">
          <button className="btn btn--ghost" type="button" onClick={onSkip} disabled={busy}>
            Пропустить калибровку
          </button>
          <button className="btn btn--primary" type="button" onClick={submit} disabled={busy}>
            {busy ? 'Сборка…' : 'Передать контекст'} <span aria-hidden>→</span>
          </button>
        </div>
      </div>
    </section>
  )
}
