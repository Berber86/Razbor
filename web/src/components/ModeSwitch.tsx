import { PROFILE_MODE_OPTIONS, profileModeMeta, type ProfileMode } from '../lib/profile-mode'

interface Props {
  mode: ProfileMode
  busy: boolean
  onChange: (mode: ProfileMode) => void
}

/**
 * Явный переключатель памяти: демо-профиль с тестовыми фактами ↔ чистый лист нового пользователя.
 * Стоит в шапке рядом с «Рентгеном профиля», выбор запоминается в localStorage.
 */
export function ModeSwitch({ mode, busy, onChange }: Props) {
  const current = profileModeMeta(mode)
  return (
    <div className="mode-switch" role="group" aria-label="режим памяти">
      <span className="mode-switch__label" title="С каким профилем работают агенты">
        память
      </span>
      {PROFILE_MODE_OPTIONS.map((option) => (
        <button
          key={option.id}
          type="button"
          className={`mode-switch__btn${option.id === mode ? ' mode-switch__btn--on' : ''}${
            option.id === 'fresh' ? ' mode-switch__btn--fresh' : ''
          }`}
          aria-pressed={option.id === mode}
          disabled={busy}
          title={option.hint}
          onClick={() => option.id !== mode && onChange(option.id)}
        >
          {option.short}
        </button>
      ))}
      <span className={`mode-switch__hint${mode === 'fresh' ? ' mode-switch__hint--fresh' : ''}`} title={current.hint}>
        {mode === 'fresh' ? 'без чужих фактов' : 'демо-данные'}
      </span>
    </div>
  )
}
