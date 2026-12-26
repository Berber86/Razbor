import type { AppliedChange, MemoryConsolidation } from '../types'

interface Props {
  consolidation: MemoryConsolidation | null
  unsynced: number
  busy: boolean
  error: string | null
  onSync: () => void
  variant?: 'panel' | 'compact'
}

function changeBadge(change: AppliedChange): { label: string; tone: string } {
  const { layer, kind } = change
  if (layer === 'life_nuances') {
    if (kind === 'added') return { label: '+ новый нюанс', tone: 'new' }
    if (kind === 'updated') return { label: '~ факт уточнён', tone: 'upd' }
    if (kind === 'refreshed') return { label: '↻ актуальность продлена', tone: 'upd' }
    if (kind === 'archived' || kind === 'removed') return { label: '− факт снят', tone: 'dim' }
    return { label: '· нюанс', tone: 'dim' }
  }
  if (layer === 'traits_and_cognitive') {
    if (kind === 'added') return { label: '+ новый паттерн', tone: 'new' }
    if (kind === 'reinforced') return { label: '↑ усилен паттерн', tone: 'up' }
    if (kind === 'weakened') return { label: '↓ ослаблен паттерн', tone: 'down' }
    if (kind === 'updated') return { label: '~ паттерн уточнён', tone: 'upd' }
    if (kind === 'removed') return { label: '− паттерн снят', tone: 'dim' }
    return { label: '· паттерн', tone: 'dim' }
  }
  if (layer === 'assets_and_superpowers') {
    if (kind === 'added') return { label: '★ Новый актив', tone: 'asset' }
    if (kind === 'reinforced') return { label: '↑ Усилен актив', tone: 'asset' }
    if (kind === 'updated') return { label: '~ актив уточнён', tone: 'upd' }
    if (kind === 'archived' || kind === 'removed') return { label: '− актив снят', tone: 'dim' }
    return { label: '★ актив', tone: 'asset' }
  }
  if (layer === 'contradictions_and_defenses') {
    if (kind === 'added') return { label: '⚡ зафиксировано противоречие', tone: 'warn' }
    if (kind === 'reinforced') return { label: '⚡ противоречие подтвердилось', tone: 'warn' }
    if (kind === 'resolved') return { label: '✓ противоречие снято', tone: 'ok' }
    if (kind === 'rejected') return { label: '✕ противоречие отклонено', tone: 'dim' }
    if (kind === 'removed') return { label: '− противоречие удалено', tone: 'dim' }
    return { label: '· противоречие', tone: 'warn' }
  }
  if (kind === 'confirmed') return { label: '✓ слепое пятно подтверждено', tone: 'ok' }
  if (kind === 'rejected') return { label: '✓ слепое пятно отвергнуто', tone: 'dim' }
  if (kind === 'added') return { label: '+ новая слепая зона', tone: 'new' }
  if (kind === 'removed') return { label: '− слепая зона удалена', tone: 'dim' }
  return { label: '· слепая зона', tone: 'dim' }
}

const LAYER_LABEL: Record<string, string> = {
  life_nuances: 'Реальность',
  traits_and_cognitive: 'Паттерны',
  contradictions_and_defenses: 'Противоречия',
  blind_spots: 'Слепые зоны',
  assets_and_superpowers: 'Активы',
}

/**
 * Блок «Синхронизация с памятью»: показывает, что именно Агент 5 записал в профиль,
 * и даёт вручную догнать память, если после досье появились новые реакции.
 */
export function MemorySync({ consolidation, unsynced, busy, error, onSync, variant = 'panel' }: Props) {
  const synced = consolidation?.status === 'applied'
  const cached = consolidation?.status === 'cached'
  const diff = consolidation?.applied_diff ?? []
  const learnings = consolidation?.learnings_summary ?? []

  return (
    <section className={`memsync memsync--${variant}${busy ? ' memsync--busy' : ''}`} aria-live="polite">
      <header className="memsync__head">
        <div className="memsync__title">
          <span className="memsync__icon" aria-hidden>
            ◈
          </span>
          <div>
            <h3>Синхронизация с памятью</h3>
            <p className="memsync__sub">что система запомнила из этой сессии</p>
          </div>
        </div>
        <div className="memsync__status">
          {busy ? (
            <span className="tag tag--warn">записываю…</span>
          ) : synced ? (
            <span className="tag tag--good">синхронизировано</span>
          ) : cached ? (
            <span className="tag tag--dim">без изменений</span>
          ) : (
            <span className="tag tag--dim">ещё не синхронизировано</span>
          )}
          {unsynced > 0 && !busy && <span className="tag tag--warn">новых реакций: {unsynced}</span>}
        </div>
      </header>

      {learnings.length > 0 && (
        <ul className="memsync__learnings">
          {learnings.map((line) => (
            <li key={line}>{line}</li>
          ))}
        </ul>
      )}

      {diff.length > 0 ? (
        <ul className="memsync__diff">
          {diff.map((change) => {
            const badge = changeBadge(change)
            return (
              <li key={`${change.layer}-${change.item_id}-${change.op}-${change.kind}`} className="memsync__row">
                <span className={`memsync__badge memsync__badge--${badge.tone}`}>{badge.label}</span>
                <span className="memsync__layer">{LAYER_LABEL[change.layer] ?? change.layer}</span>
                <span className="memsync__text">{change.text}</span>
              </li>
            )
          })}
        </ul>
      ) : (
        !busy && <p className="memsync__empty">Пока нечего запоминать: система ждёт досье и ваши реакции на него.</p>
      )}

      {consolidation?.note && <p className="memsync__note">{consolidation.note}</p>}
      {error && <p className="memsync__error">{error}</p>}

      <div className="memsync__actions">
        <button type="button" className="btn btn--ghost btn--small" disabled={busy} onClick={onSync}>
          {unsynced > 0 ? 'обновить память с учётом реакций' : 'пересобрать память'}
        </button>
        <span className="memsync__hint">
          учтено реакций: {consolidation?.synced_interactions_count ?? 0}
          {consolidation?.timestamp ? ` · ${new Date(consolidation.timestamp).toLocaleTimeString('ru-RU', { hour: '2-digit', minute: '2-digit' })}` : ''}
        </span>
      </div>
    </section>
  )
}
