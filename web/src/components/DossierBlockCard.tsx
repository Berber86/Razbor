import { useState } from 'react'
import { Markdown } from './Markdown'
import type { DossierAction, DossierBlock } from '../types'

interface Props {
  block: DossierBlock
  index: number
  busy: boolean
  onReact: (action: DossierAction, note: string | null) => void
}

const BLOCK_KICKER: Record<string, string> = {
  verdict: 'вердикт',
  reality_vs_strategy: 'реальность vs стратегия',
  self_deception: 'самообман',
  hidden_context: 'скрытый контекст',
  root_reframing: 'смена рамки',
  failure_modes: 'риски срыва',
  leverage_action: 'рычаг',
}

// Метка типа блока: смена рамки и риски срыва не должны читаться как обычный текст.
const BLOCK_MARK: Record<string, string> = {
  verdict: '◆',
  reality_vs_strategy: '▣',
  self_deception: '↺',
  hidden_context: '◐',
  root_reframing: '⌖',
  failure_modes: '△',
  leverage_action: '→',
}

const MODE_LABEL: Record<string, string> = {
  resistance: 'сопротивление',
  model_miss: 'промах модели',
}

const TYPE_LABEL: Record<string, string> = {
  challenge: 'разбор возражения',
  deep_dive: 'углубление',
}

function formatTime(raw: string): string {
  const date = new Date(raw)
  if (Number.isNaN(date.getTime())) return ''
  return date.toLocaleString('ru-RU', { day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit' })
}

/**
 * Блок досье: markdown-текст, ссылки на факты, тред уточнений и три действия.
 * «Оспорить» открывает поле ввода; ответ стратега остаётся в треде под блоком.
 */
export function DossierBlockCard({ block, index, busy, onReact }: Props) {
  const [challenging, setChallenging] = useState(false)
  const [note, setNote] = useState('')

  const rewritten = block.interactions.some((item) => item.type === 'challenge' && item.updated_content)
  const lastRewrite = [...block.interactions].reverse().find((item) => item.updated_content)

  const submitChallenge = () => {
    const cleaned = note.trim()
    if (busy || cleaned.length < 3) return
    onReact('challenge', cleaned)
    setNote('')
    setChallenging(false)
  }

  return (
    <article
      className={`dossier-block${block.feedback === 'hit' ? ' dossier-block--hit' : ''}${
        block.feedback === 'challenged' ? ' dossier-block--challenged' : ''
      }`}
      id={`dossier-${block.id}`}
    >
      <header className="dossier-block__head">
        <div className="dossier-block__meta">
          <span className="dossier-block__num">{String(index + 1).padStart(2, '0')}</span>
          <span className={`dossier-block__kicker dossier-block__kicker--${block.id}`}>
            <span className="dossier-block__mark" aria-hidden="true">
              {BLOCK_MARK[block.id] ?? '·'}
            </span>
            {BLOCK_KICKER[block.id] ?? block.id}
          </span>
          {block.feedback === 'hit' && <span className="tag tag--good">в точку</span>}
          {block.feedback === 'challenged' && <span className="tag tag--warn">оспорено</span>}
          {rewritten && <span className="tag tag--dim">блок обновлён</span>}
        </div>
        <h2 className="dossier-block__title">{block.title}</h2>
      </header>

      <Markdown
        text={block.content}
        className={`dossier-block__content${block.id === 'leverage_action' ? ' dossier-block__content--roadmap' : ''}`}
      />

      {lastRewrite && (
        <p className="dossier-block__rewrite">
          Версия переписана после разбора возражения ({formatTime(lastRewrite.timestamp)}): ниже — тред, в котором
          стратег объяснил, что именно изменилось.
        </p>
      )}

      {block.evidence_refs.length > 0 && (
        <div className="dossier-block__refs">
          <span className="dossier-block__refs-label">на чём основано</span>
          {block.evidence_refs.map((ref) => (
            <code key={ref} className="dossier-block__ref">
              {ref}
            </code>
          ))}
        </div>
      )}

      {block.interactions.length > 0 && (
        <div className="thread">
          {block.interactions.map((item, itemIndex) => (
            <div
              key={`${item.timestamp}-${itemIndex}`}
              className={`thread__item${item.mode === 'model_miss' ? ' thread__item--miss' : ''}`}
            >
              <div className="thread__head">
                <span className="thread__type">{TYPE_LABEL[item.type] ?? item.type}</span>
                {item.mode && (
                  <span className={`thread__mode thread__mode--${item.mode}`}>{MODE_LABEL[item.mode] ?? item.mode}</span>
                )}
                <span className="thread__time">{formatTime(item.timestamp)}</span>
              </div>
              {item.user_note && <blockquote className="thread__note">{item.user_note}</blockquote>}
              <Markdown text={item.strategist_reply} className="thread__reply" />
              {item.updated_content && (
                <div className="thread__updated">
                  <span className="thread__updated-label">
                    {item.type === 'challenge' ? 'новая редакция блока применена' : 'расширенная редакция блока'}
                  </span>
                  <Markdown text={item.updated_content} />
                </div>
              )}
            </div>
          ))}
        </div>
      )}

      <div className="dossier-block__actions">
        <button
          type="button"
          className={`btn btn--ghost btn--small${block.feedback === 'hit' ? ' btn--active' : ''}`}
          disabled={busy}
          onClick={() => onReact('hit', null)}
        >
          {block.feedback === 'hit' ? '✓ в точку' : 'в точку'}
        </button>
        <button
          type="button"
          className="btn btn--ghost btn--small"
          disabled={busy}
          onClick={() => onReact('deep_dive', null)}
        >
          {busy ? 'стратег думает…' : 'копнуть глубже'}
        </button>
        <button
          type="button"
          className={`btn btn--ghost btn--small${challenging ? ' btn--active' : ''}`}
          disabled={busy}
          onClick={() => setChallenging((value) => !value)}
        >
          оспорить
        </button>
        {block.feedback === 'challenged' && !challenging && (
          <span className="dossier-block__hint">возражение сохранено в журнале сессии</span>
        )}
      </div>

      {challenging && (
        <div className="challenge">
          <label className="challenge__label" htmlFor={`challenge-${block.id}`}>
            в чём промах или возражение?
          </label>
          <textarea
            id={`challenge-${block.id}`}
            className="challenge__input"
            value={note}
            rows={3}
            disabled={busy}
            placeholder="Одно-два предложения по факту: что здесь неверно или чего стратег не знает"
            onChange={(event) => setNote(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === 'Enter' && (event.metaKey || event.ctrlKey)) submitChallenge()
            }}
          />
          <div className="challenge__foot">
            <span className="challenge__hint">агент ответит по фактам: либо объяснит защиту, либо перепишет блок</span>
            <button
              type="button"
              className="btn btn--primary btn--small"
              disabled={busy || note.trim().length < 3}
              onClick={submitChallenge}
            >
              {busy ? 'разбираю…' : 'отправить возражение'}
            </button>
          </div>
        </div>
      )}
    </article>
  )
}
