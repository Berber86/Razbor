import type { ProfileMode } from '../types'

interface Props {
  open: boolean
  busy: boolean
  profileMode: ProfileMode
  onClose: () => void
  /** очистить только текущую сессию и локальный черновик — память профиля остаётся */
  onClearSession: () => void
  /** очистить сессию и вернуть память профиля к исходному состоянию */
  onClearAll: () => void
}

/**
 * Принудительный сброс: прогресс сессии восстанавливается после обновления страницы,
 * поэтому стереть его можно только здесь — осознанно и с явным выбором «память тоже».
 */
export function ResetDialog({ open, busy, profileMode, onClose, onClearSession, onClearAll }: Props) {
  if (!open) return null

  const memoryResult = profileMode === 'fresh' ? 'память станет пустой' : 'демо-профиль вернётся к исходным фактам'

  return (
    <div className="modal-backdrop" role="presentation" onMouseDown={onClose}>
      <div
        className="dialog dialog--reset"
        role="dialog"
        aria-modal="true"
        aria-labelledby="reset-title"
        onMouseDown={(event) => event.stopPropagation()}
      >
        <div className="dialog__head">
          <span className="dialog__icon" aria-hidden>
            ⟲
          </span>
          <div>
            <div className="dialog__kicker">сброс</div>
            <h2 className="dialog__title" id="reset-title">
              Начать с чистого листа
            </h2>
          </div>
          <button type="button" className="dialog__close" onClick={onClose} aria-label="закрыть">
            ✕
          </button>
        </div>

        <p className="dialog__intro">
          Прогресс сессии лежит в этом браузере и переживает обновление страницы. Кнопки ниже стирают его
          принудительно — вернуть будет нельзя.
        </p>

        <div className="reset-options">
          <div className="reset-option">
            <div className="reset-option__text">
              <b>Сбросить сессию</b>
              <span>
                Вход, калибровка, рой, зонды и досье очищаются. Память профиля остаётся: следующая сессия
                увидит всё, что система уже знает о тебе.
              </span>
            </div>
            <button type="button" className="btn btn--ghost btn--small" disabled={busy} onClick={onClearSession}>
              сбросить сессию
            </button>
          </div>

          <div className="reset-option">
            <div className="reset-option__text">
              <b>Сбросить всё, включая память</b>
              <span>
                Сессия и накопленный профиль очищаются: {memoryResult}. Агенты снова начнут с нуля.
              </span>
            </div>
            <button type="button" className="btn btn--danger btn--small" disabled={busy} onClick={onClearAll}>
              стереть всё
            </button>
          </div>
        </div>

        <div className="dialog__foot">
          <button type="button" className="btn btn--ghost" onClick={onClose} disabled={busy}>
            отмена
          </button>
        </div>
      </div>
    </div>
  )
}
