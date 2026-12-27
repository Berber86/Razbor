import { useEffect, useRef, useState } from 'react'
import type { Health, ProfileView } from '../types'

const EXAMPLES = [
  'Хочу уйти из найма и делать свой продукт, но третий год не могу начать.',
  'Мать не хочет переезжать в пансионат, а я не могу с ней об этом говорить.',
  'Выбираю между переездом в Берлин и остаться в Москве с семьёй. Боюсь ошибиться.',
]

const MIN_LENGTH = 8

interface Props {
  health: Health | null
  profile: ProfileView
  busy: boolean
  initialQuery: string
  onOpenProfile: () => void
  onSubmit: (query: string) => void
}

export function InputScreen({ health, profile, busy, initialQuery, onOpenProfile, onSubmit }: Props) {
  const [value, setValue] = useState(initialQuery)
  const textareaRef = useRef<HTMLTextAreaElement>(null)

  useEffect(() => {
    textareaRef.current?.focus()
  }, [])

  const trimmed = value.trim()
  const ready = trimmed.length >= MIN_LENGTH

  const traits = profile.traits_and_cognitive.length
  const facts = profile.life_nuances.filter((item) => !item.is_expired).length
  const contradictions = profile.contradictions_and_defenses.length
  const blindSpots = profile.blind_spots.length
  const assets = profile.assets_and_superpowers.length
  const memoryItems = traits + facts + contradictions + blindSpots + assets

  const submit = () => {
    if (!ready || busy) return
    onSubmit(trimmed)
  }

  return (
    <section className="screen screen--input">
      <div className="screen__head">
        <span className="kicker">01 — вход</span>
        <h1 className="screen__title">
          Опиши ситуацию, тупик или решение, где ты сейчас буксуешь.
        </h1>
        <p className="screen__lede">
          1–3 предложения, без предысторий. Чем меньше воды, тем точнее вопросы.
        </p>
      </div>

      <div className="memory-card">
        <div className="memory-card__head">
          <span className="memory-card__kicker">ваша память</span>
          <span className={`badge ${memoryItems > 0 ? 'badge--live' : 'badge--ghost'}`}>
            {memoryItems > 0 ? `${memoryItems} записей` : 'пока пусто'}
          </span>
        </div>
        <p className="memory-card__text">
          {memoryItems > 0
            ? 'Агенты уже опираются на этот профиль. Любую запись можно посмотреть, поправить или удалить — правка сохранится сразу.'
            : 'Это ваш личный профиль: чужих фактов и демо-примеров здесь нет. После первого разбора память начнёт пополняться, и вы сможете её править.'}
        </p>
        <div className="memory-card__counts" aria-label="состав памяти">
          <span><b>{facts}</b> фактов</span>
          <span><b>{traits}</b> паттернов</span>
          <span><b>{contradictions}</b> противоречий</span>
          <span><b>{blindSpots}</b> слепых зон</span>
          <span><b>{assets}</b> активов</span>
        </div>
        <button type="button" className="btn btn--ghost btn--small memory-card__open" onClick={onOpenProfile}>
          смотреть и редактировать память <span aria-hidden>→</span>
        </button>
      </div>

      <div className="field">
        <div className="field__label">
          <span>запрос</span>
          <span className={ready ? 'field__counter' : 'field__counter field__counter--low'}>
            {trimmed.length.toString().padStart(3, '0')} симв.
          </span>
        </div>
        <textarea
          ref={textareaRef}
          className="field__input"
          value={value}
          spellCheck={false}
          rows={6}
          maxLength={4000}
          placeholder="Что происходит и где вы застряли? Опишите только суть — 1–3 предложения."
          onChange={(event) => setValue(event.target.value)}
          onKeyDown={(event) => {
            if ((event.ctrlKey || event.metaKey) && event.key === 'Enter') {
              event.preventDefault()
              submit()
            }
          }}
        />
        <div className="field__foot">
          <span className="hint">
            <kbd>Ctrl</kbd> + <kbd>Enter</kbd> — отправить
          </span>
          <button className="btn btn--primary" onClick={submit} disabled={!ready || busy}>
            {busy ? 'Разбор…' : 'Запустить разбор'} <span aria-hidden>→</span>
          </button>
        </div>
      </div>

      <div className="examples">
        <span className="examples__label">примеры формулировок — только для ориентира, в поле не подставляются</span>
        <div className="examples__list">
          {EXAMPLES.map((example) => (
            <span key={example} className="example example--static">
              {example}
            </span>
          ))}
        </div>
      </div>

      <div className="system-line">
        <span className="dot dot--live" />
        агент 1 — context_gap_analyzer ·{' '}
        {health ? (
          <>
            режим {health.llm_mode === 'mock' ? 'MOCK LLM (без сети)' : 'LIVE LLM'} · память в этом браузере:{' '}
            {profile.user_id}
          </>
        ) : (
          'нет связи с API'
        )}
      </div>
    </section>
  )
}
