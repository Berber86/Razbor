import { useEffect, useRef, useState } from 'react'
import type { ProfileMode } from '../lib/profile-mode'
import { profileModeMeta } from '../lib/profile-mode'
import type { Health } from '../types'

const EXAMPLES = [
  'Хочу уйти из найма и делать свой продукт, но третий год не могу начать.',
  'Мать не хочет переезжать в пансионат, а я не могу с ней об этом говорить.',
  'Выбираю между переездом в Берлин и остаться в Москве с семьёй. Боюсь ошибиться.',
]

const MIN_LENGTH = 8

interface Props {
  health: Health | null
  busy: boolean
  initialQuery: string
  profileMode: ProfileMode
  onSwitchProfileMode: (mode: ProfileMode) => void
  onSubmit: (query: string) => void
}

export function InputScreen({
  health,
  busy,
  initialQuery,
  profileMode,
  onSwitchProfileMode,
  onSubmit,
}: Props) {
  const [value, setValue] = useState(initialQuery)
  const textareaRef = useRef<HTMLTextAreaElement>(null)

  useEffect(() => {
    textareaRef.current?.focus()
  }, [])

  const trimmed = value.trim()
  const ready = trimmed.length >= MIN_LENGTH

  const memoryState = health?.profile_modes?.[profileMode]
  const traits = memoryState?.traits_count ?? 0
  const facts = memoryState?.current_facts_count ?? 0
  const blindSpots = memoryState?.blind_spots_count ?? 0
  const assets = memoryState?.assets_count ?? 0
  const memoryItems = traits + facts + blindSpots + assets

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

      <div className={`mode-note mode-note--${profileMode}`}>
        <span className="mode-note__tag">{profileModeMeta(profileMode).label}</span>
        {profileMode === 'fresh' ? (
          memoryItems > 0 ? (
            <>
              Память из прошлых сессий: <b>{traits}</b> черт, <b>{facts}</b> фактов, <b>{blindSpots}</b> слепых зон,
              <b>{assets}</b> активов.
              Агенты учтут этот контекст и дополнят его после разбора — факты видны в «Рентгене профиля».
            </>
          ) : (
            <>
              Память пуста: агенты не знают о вас ни одного факта и будут спрашивать с нуля. Всё, что поймут в
              сессиях, останется в этом профиле — его видно в «Рентгене профиля».
            </>
          )
        ) : (
          <>
            Сейчас агенты видят тестовый профиль <code>u_test_001</code>: ипотека, сгоревший оффер, мать в Твери и другие
            чужие факты. Для реальной работы переключите память на «чистый».
          </>
        )}
        <button
          type="button"
          className="mode-note__switch"
          disabled={busy}
          onClick={() => onSwitchProfileMode(profileMode === 'fresh' ? 'demo' : 'fresh')}
        >
          {profileMode === 'fresh' ? 'показать демо-профиль' : 'перейти на чистый лист'}
        </button>
        <span className="mode-note__memory">
          {memoryItems > 0
            ? `в памяти ${memoryItems} записей · сессия восстанавливается после обновления страницы`
            : 'память пополняется после каждого разбора · сессия восстанавливается после обновления страницы'}
        </span>
        <span className="mode-note__hint">ключ, провайдер и модель — кнопка ⚿ в шапке</span>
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
          placeholder="Например: «Держусь за текущую работу, хотя выгорел окончательно. Ищу нового подрядчика, но боюсь смены»."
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
        <span className="examples__label">тестовые формулировки</span>
        <div className="examples__list">
          {EXAMPLES.map((example) => (
            <button
              key={example}
              className="example"
              type="button"
              onClick={() => {
                setValue(example)
                textareaRef.current?.focus()
              }}
            >
              {example}
            </button>
          ))}
        </div>
      </div>

      <div className="system-line">
        <span className="dot dot--live" />
        агент 1 — context_gap_analyzer ·{' '}
        {health ? (
          <>
            режим {health.llm_mode === 'mock' ? 'MOCK LLM (без сети)' : 'LIVE LLM'} · память{' '}
            {profileMode === 'fresh' ? 'чистый лист' : 'демо'}:{' '}
            {health.profile_loaded ? health.profile_user_id : 'не найден'}
          </>
        ) : (
          'нет связи с API'
        )}
      </div>
    </section>
  )
}
