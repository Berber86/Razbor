import { useCallback, useEffect, useState } from 'react'
import { api, ApiError } from '../api'
import type { ProfileMode } from '../types'
import type {
  BlindSpot,
  BlindSpotStatus,
  Contradiction,
  ImpactWeight,
  LifeCategory,
  LifeNuance,
  MemoryLayer,
  ProfileView,
  Trait,
} from '../types'

interface Props {
  open: boolean
  mode: ProfileMode
  onClose: () => void
  /** после сброса памяти App сбрасывает текущую сессию: старые диффы больше не актуальны */
  onProfileReset: () => void
}

const CATEGORY_LABEL: Record<LifeCategory, string> = {
  finance: 'деньги',
  relationships: 'отношения',
  health: 'здоровье/энергия',
  career: 'работа',
  obligations: 'обязательства',
}

const IMPACT_LABEL: Record<ImpactWeight, string> = { low: 'низкая', medium: 'средняя', high: 'высокая' }

const TABS: { layer: MemoryLayer; label: string; hint: string }[] = [
  { layer: 'life_nuances', label: 'моя реальность', hint: 'факты с TTL' },
  { layer: 'traits_and_cognitive', label: 'паттерны и черты', hint: 'уверенность и подтверждения' },
  { layer: 'contradictions_and_defenses', label: 'противоречия и защиты', hint: 'слова vs поведение' },
  { layer: 'blind_spots', label: 'слепые зоны', hint: 'догадки, не факты' },
]

const BLIND_STATUS_LABEL: Record<BlindSpotStatus, string> = {
  latent: 'латентная',
  testing: 'проверяется',
  confirmed: 'подтверждена',
  rejected: 'отклонена',
}

function percent(value: number): string {
  return `${Math.round(value * 100)}%`
}

function dateLabel(raw: string | null): string {
  if (!raw) return '—'
  const date = new Date(raw)
  if (Number.isNaN(date.getTime())) return '—'
  return date.toLocaleDateString('ru-RU', { day: '2-digit', month: '2-digit', year: 'numeric' })
}

function errorText(unknown: unknown): string {
  if (unknown instanceof ApiError) {
    const parts = [unknown.message, ...unknown.details]
    return parts.filter(Boolean).join(' · ')
  }
  return unknown instanceof Error ? unknown.message : 'Неизвестная ошибка'
}

/**
 * «Рентген профиля»: прозрачный доступ ко всем четырём слоям памяти.
 * Любая правка сразу пишется в профиль (PATCH/DELETE/POST) и возвращается новым снимком.
 */
export function ProfileXray({ open, mode, onClose, onProfileReset }: Props) {
  const [profile, setProfile] = useState<ProfileView | null>(null)
  const [tab, setTab] = useState<MemoryLayer>('life_nuances')
  const [loading, setLoading] = useState(false)
  const [busyId, setBusyId] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)

  const [editingId, setEditingId] = useState<string | null>(null)
  const [draft, setDraft] = useState('')
  const [draftImpact, setDraftImpact] = useState<ImpactWeight>('medium')

  const [adding, setAdding] = useState(false)
  const [newFact, setNewFact] = useState('')
  const [newCategory, setNewCategory] = useState<LifeCategory>('finance')
  const [newImpact, setNewImpact] = useState<ImpactWeight>('high')
  const [newTtl, setNewTtl] = useState('')
  const [confirmReset, setConfirmReset] = useState(false)

  const resetMemory = async () => {
    if (!confirmReset) {
      setConfirmReset(true)
      return
    }
    setConfirmReset(false)
    setBusyId('reset')
    setError(null)
    setNotice(null)
    try {
      const result = await api.resetProfile()
      setProfile(result.profile)
      setNotice(result.message)
      onProfileReset()
    } catch (unknown) {
      setError(errorText(unknown))
    } finally {
      setBusyId(null)
    }
  }

  const load = useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      setProfile(await api.getProfile())
    } catch (unknown) {
      setError(errorText(unknown))
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    if (open) {
      setNotice(null)
      setEditingId(null)
      setAdding(false)
      setConfirmReset(false)
      void load()
    }
  }, [open, load])

  useEffect(() => {
    if (!open) return
    const onKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape') onClose()
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [open, onClose])

  const apply = (result: { profile: ProfileView; message: string | null }) => {
    setProfile(result.profile)
    if (result.message) setNotice(result.message)
  }

  const run = async (key: string, action: () => Promise<{ profile: ProfileView; message: string | null }>) => {
    setBusyId(key)
    setError(null)
    setNotice(null)
    try {
      apply(await action())
    } catch (unknown) {
      setError(errorText(unknown))
    } finally {
      setBusyId(null)
    }
  }

  const startEdit = (item: { id: string }, value: string, impact?: ImpactWeight) => {
    setEditingId(item.id)
    setDraft(value)
    setDraftImpact(impact ?? 'medium')
    setAdding(false)
  }

  const saveNuance = (item: LifeNuance) =>
    run(item.id, async () => {
      const result = await api.patchProfileItem('life_nuances', item.id, {
        fact: draft,
        impact_weight: draftImpact,
        verified_by_user: true,
      })
      setEditingId(null)
      return result
    })

  const saveTrait = (item: Trait) =>
    run(item.id, async () => {
      const result = await api.patchProfileItem('traits_and_cognitive', item.id, { label: draft })
      setEditingId(null)
      return result
    })

  const saveBlind = (item: BlindSpot) =>
    run(item.id, async () => {
      const result = await api.patchProfileItem('blind_spots', item.id, { hypothesis: draft })
      setEditingId(null)
      return result
    })

  const createFact = () =>
    run('new', async () => {
      const result = await api.createNuance({
        category: newCategory,
        fact: newFact.trim(),
        impact_weight: newImpact,
        ttl_days: newTtl.trim() ? Number(newTtl) : undefined,
      })
      setAdding(false)
      setNewFact('')
      setNewTtl('')
      return result
    })

  const remove = (layer: MemoryLayer, itemId: string) =>
    run(itemId, async () => {
      const result = await api.deleteProfileItem(layer, itemId)
      return { profile: result.profile, message: result.message }
    })

  const setStatus = (layer: MemoryLayer, itemId: string, status: string) =>
    run(itemId, async () => {
      const result = await api.patchProfileItem(layer, itemId, { status })
      return { profile: result.profile, message: result.message }
    })

  const refreshTtl = (item: LifeNuance) =>
    run(item.id, async () => {
      const result = await api.patchProfileItem('life_nuances', item.id, { extend_ttl: true })
      return { profile: result.profile, message: result.message }
    })

  const setTraitConfidence = (item: Trait, value: number) =>
    run(item.id, async () => {
      const result = await api.patchProfileItem('traits_and_cognitive', item.id, { confidence: value })
      return { profile: result.profile, message: result.message }
    })

  if (!open) return null

  const counts: Record<MemoryLayer, number> = {
    life_nuances: profile?.life_nuances.length ?? 0,
    traits_and_cognitive: profile?.traits_and_cognitive.length ?? 0,
    contradictions_and_defenses: profile?.contradictions_and_defenses.length ?? 0,
    blind_spots: profile?.blind_spots.length ?? 0,
  }

  const editingBox = (onSave: () => void, placeholder: string) => (
    <div className="xray__edit">
      <textarea
        className="xray__textarea"
        rows={2}
        value={draft}
        autoFocus
        placeholder={placeholder}
        onChange={(event) => setDraft(event.target.value)}
      />
      <div className="xray__edit-actions">
        <button
          type="button"
          className="btn btn--primary btn--small"
          disabled={draft.trim().length < 3 || busyId !== null}
          onClick={onSave}
        >
          сохранить
        </button>
        <button type="button" className="btn btn--ghost btn--small" onClick={() => setEditingId(null)}>
          отмена
        </button>
      </div>
    </div>
  )

  return (
    <div
      className="xray-backdrop"
      onMouseDown={(event) => {
        if (event.target === event.currentTarget) onClose()
      }}
    >
      <section className="xray" role="dialog" aria-modal="true" aria-labelledby="xray-title">
        <header className="xray__head">
          <div>
            <span className="kicker">рентген профиля · 4 слоя памяти</span>
            <h2 className="xray__title" id="xray-title">
              Что система знает о вас
            </h2>
            <p className="xray__lede">
              Здесь всё, на что опираются агенты. Каждую запись можно поправить или удалить — правка сохраняется в профиль
              сразу и переживает следующие сессии.
            </p>
          </div>
          <div className="xray__head-side">
            <span className={`badge ${mode === 'fresh' ? 'badge--live' : 'badge--warn'}`}>
              {mode === 'fresh' ? 'чистый лист' : 'демо-профиль'}
            </span>
            <span className="badge badge--ghost">
              обновлено {dateLabel(profile?.updated_at ?? null)}
            </span>
            <button type="button" className="xray__close" onClick={onClose} aria-label="Закрыть рентген профиля">
              ✕
            </button>
          </div>
        </header>

        <nav className="xray__tabs" role="tablist" aria-label="слои памяти">
          {TABS.map((item) => (
            <button
              key={item.layer}
              type="button"
              role="tab"
              aria-selected={tab === item.layer}
              className={`xray__tab${tab === item.layer ? ' xray__tab--on' : ''}`}
              onClick={() => {
                setTab(item.layer)
                setEditingId(null)
              }}
            >
              <span className="xray__tab-label">{item.label}</span>
              <span className="xray__tab-hint">{item.hint}</span>
              <span className="xray__tab-count">{counts[item.layer]}</span>
            </button>
          ))}
        </nav>

        {(error || notice) && (
          <div className={`xray__flash${error ? ' xray__flash--error' : ''}`} role={error ? 'alert' : 'status'}>
            <span>{error ?? notice}</span>
            <button type="button" className="btn btn--ghost btn--small" onClick={() => { setError(null); setNotice(null) }}>
              закрыть
            </button>
          </div>
        )}

        {mode === 'fresh' && (
          <p className="xray__mode-note">
            Это память нового пользователя: чужих фактов здесь нет. Всё, что появится ниже, — из ваших собственных сессий;
            пустой профиль означает, что агенты пока ничего о вас не знают и будут спрашивать.
          </p>
        )}

        <div className="xray__body">
          {loading && !profile && <p className="xray__empty">читаю профиль…</p>}

          {profile && tab === 'life_nuances' && (
            <div className="xray__list">
              <div className="xray__toolbar">
                <span className="xray__count">
                  {profile.life_nuances.length} фактов · актуальны {profile.life_nuances.filter((item) => !item.is_expired).length}
                </span>
                <button type="button" className="btn btn--primary btn--small" onClick={() => { setAdding((value) => !value); setEditingId(null) }}>
                  + добавить факт
                </button>
              </div>

              {adding && (
                <div className="xray__new">
                  <div className="xray__new-row">
                    <label className="xray__field">
                      <span>категория</span>
                      <select value={newCategory} onChange={(event) => setNewCategory(event.target.value as LifeCategory)}>
                        {(Object.keys(CATEGORY_LABEL) as LifeCategory[]).map((key) => (
                          <option key={key} value={key}>
                            {CATEGORY_LABEL[key]}
                          </option>
                        ))}
                      </select>
                    </label>
                    <label className="xray__field">
                      <span>вес</span>
                      <select value={newImpact} onChange={(event) => setNewImpact(event.target.value as ImpactWeight)}>
                        {(Object.keys(IMPACT_LABEL) as ImpactWeight[]).map((key) => (
                          <option key={key} value={key}>
                            {IMPACT_LABEL[key]}
                          </option>
                        ))}
                      </select>
                    </label>
                    <label className="xray__field xray__field--narrow">
                      <span>TTL, дней</span>
                      <input
                        value={newTtl}
                        inputMode="numeric"
                        placeholder="авто"
                        onChange={(event) => setNewTtl(event.target.value.replace(/\D/g, '').slice(0, 4))}
                      />
                    </label>
                  </div>
                  <textarea
                    className="xray__textarea"
                    rows={2}
                    value={newFact}
                    placeholder="Только факт, без оценок: «резерв на 2 месяца», «мать требует помощи 25 000 ₽/мес»"
                    onChange={(event) => setNewFact(event.target.value)}
                  />
                  <div className="xray__edit-actions">
                    <button
                      type="button"
                      className="btn btn--primary btn--small"
                      disabled={newFact.trim().length < 4 || busyId !== null}
                      onClick={createFact}
                    >
                      добавить
                    </button>
                    <button type="button" className="btn btn--ghost btn--small" onClick={() => setAdding(false)}>
                      отмена
                    </button>
                  </div>
                </div>
              )}

              {profile.life_nuances.length === 0 && <p className="xray__empty">Фактов пока нет.</p>}

              {profile.life_nuances.map((item) => (
                <article key={item.id} className={`xray-card${item.is_expired ? ' xray-card--stale' : ''}`}>
                  <div className="xray-card__top">
                    <span className="xray-card__id">{item.id}</span>
                    <span className="tag">{CATEGORY_LABEL[item.category]}</span>
                    <span className={`tag${item.impact_weight === 'high' ? ' tag--warn' : ''}`}>
                      вес: {IMPACT_LABEL[item.impact_weight]}
                    </span>
                    {item.is_expired ? (
                      <span className="tag tag--danger">устарел — проверьте</span>
                    ) : (
                      <span className="tag tag--dim">актуален до {dateLabel(item.expires_at)}</span>
                    )}
                    {item.verified_by_user && <span className="tag tag--good">подтверждён мной</span>}
                  </div>

                  {editingId === item.id ? (
                    <div className="xray__edit">
                      {editingBox(() => saveNuance(item), 'Факт без оценок и прогнозов')}
                      <label className="xray__field xray__field--inline">
                        <span>вес</span>
                        <select value={draftImpact} onChange={(event) => setDraftImpact(event.target.value as ImpactWeight)}>
                          {(Object.keys(IMPACT_LABEL) as ImpactWeight[]).map((key) => (
                            <option key={key} value={key}>
                              {IMPACT_LABEL[key]}
                            </option>
                          ))}
                        </select>
                      </label>
                    </div>
                  ) : (
                    <p className="xray-card__text">{item.fact}</p>
                  )}

                  <div className="xray-card__actions">
                    <button type="button" className="btn btn--ghost btn--small" onClick={() => startEdit(item, item.fact, item.impact_weight)}>
                      редактировать
                    </button>
                    <button type="button" className="btn btn--ghost btn--small" disabled={busyId !== null} onClick={() => refreshTtl(item)}>
                      подтвердить актуальность
                    </button>
                    <button type="button" className="btn btn--ghost btn--small btn--danger" disabled={busyId !== null} onClick={() => remove('life_nuances', item.id)}>
                      удалить
                    </button>
                  </div>
                </article>
              ))}
            </div>
          )}

          {profile && tab === 'traits_and_cognitive' && (
            <div className="xray__list">
              <div className="xray__toolbar">
                <span className="xray__count">{profile.traits_and_cognitive.length} паттернов</span>
                <span className="xray__hint">уверенность ниже 50% — ещё догадка, выше 80% — система опирается как на факт</span>
              </div>
              {profile.traits_and_cognitive.map((item: Trait) => (
                <article key={item.id} className="xray-card">
                  <div className="xray-card__top">
                    <span className="xray-card__id">{item.id}</span>
                    <span className={`tag${item.source === 'user_edited' ? ' tag--good' : ''}`}>
                      {item.source === 'user_edited' ? 'правка пользователя' : 'выведено системой'}
                    </span>
                    <span className="tag tag--dim">подтверждений: {item.evidence_count}</span>
                  </div>

                  {editingId === item.id ? (
                    editingBox(() => saveTrait(item), 'Как сформулировать паттерн по-вашему')
                  ) : (
                    <p className="xray-card__text">{item.label}</p>
                  )}

                  <div className="xray-bar" title={`уверенность ${percent(item.confidence)}`}>
                    <span className="xray-bar__fill" style={{ width: `${Math.round(item.confidence * 100)}%` }} />
                    <span className="xray-bar__label">{percent(item.confidence)}</span>
                  </div>

                  <div className="xray-card__actions">
                    <button type="button" className="btn btn--ghost btn--small" onClick={() => startEdit(item, item.label)}>
                      редактировать
                    </button>
                    <button
                      type="button"
                      className="btn btn--ghost btn--small"
                      disabled={busyId !== null}
                      onClick={() => setTraitConfidence(item, Math.max(0.1, Number((item.confidence - 0.2).toFixed(2))))}
                      title="Понизить уверенность на 20 пунктов"
                    >
                      не про меня
                    </button>
                    <button type="button" className="btn btn--ghost btn--small btn--danger" disabled={busyId !== null} onClick={() => remove('traits_and_cognitive', item.id)}>
                      удалить
                    </button>
                  </div>
                </article>
              ))}
              {profile.traits_and_cognitive.length === 0 && <p className="xray__empty">Паттернов пока нет.</p>}
            </div>
          )}

          {profile && tab === 'contradictions_and_defenses' && (
            <div className="xray__list">
              <div className="xray__toolbar">
                <span className="xray__count">{profile.contradictions_and_defenses.length} расхождений</span>
                <span className="xray__hint">resistance — насколько система считает это защитой, а не случайностью</span>
              </div>
              {profile.contradictions_and_defenses.map((item: Contradiction) => (
                <article key={item.id} className={`xray-card${item.status !== 'active' ? ' xray-card--muted' : ''}`}>
                  <div className="xray-card__top">
                    <span className="xray-card__id">{item.id}</span>
                    <span className={`tag${item.status === 'resolved' ? ' tag--good' : item.status === 'rejected_by_user' ? ' tag--danger' : ' tag--warn'}`}>
                      {item.status === 'active' ? 'активно' : item.status === 'resolved' ? 'решено' : 'ошибочный вывод'}
                    </span>
                    <span className="tag tag--dim">случаев: {item.evidence_count}</span>
                  </div>
                  <div className="xray-split">
                    <div>
                      <span className="xray-split__label">декларирует</span>
                      <p className="xray-card__text">{item.declared}</p>
                    </div>
                    <div>
                      <span className="xray-split__label">делает на самом деле</span>
                      <p className="xray-card__text">{item.observed_pattern}</p>
                    </div>
                  </div>
                  <p className="xray-card__defense">Защитный механизм: {item.defense_mechanism}</p>
                  <div className="xray-bar xray-bar--warn">
                    <span className="xray-bar__fill" style={{ width: `${Math.round(item.resistance_level * 100)}%` }} />
                    <span className="xray-bar__label">сопротивление {percent(item.resistance_level)}</span>
                  </div>
                  <div className="xray-card__actions">
                    <button type="button" className="btn btn--ghost btn--small" disabled={busyId !== null || item.status === 'resolved'} onClick={() => setStatus('contradictions_and_defenses', item.id, 'resolved')}>
                      отметить решённым
                    </button>
                    <button type="button" className="btn btn--ghost btn--small" disabled={busyId !== null || item.status === 'rejected_by_user'} onClick={() => setStatus('contradictions_and_defenses', item.id, 'rejected_by_user')}>
                      ошибочный вывод
                    </button>
                    <button type="button" className="btn btn--ghost btn--small btn--danger" disabled={busyId !== null} onClick={() => remove('contradictions_and_defenses', item.id)}>
                      удалить
                    </button>
                  </div>
                </article>
              ))}
              {profile.contradictions_and_defenses.length === 0 && <p className="xray__empty">Расхождений не зафиксировано.</p>}
            </div>
          )}

          {profile && tab === 'blind_spots' && (
            <div className="xray__list">
              <div className="xray__toolbar">
                <span className="xray__count">{profile.blind_spots.length} зон</span>
                <span className="xray__hint">это гипотезы, а не факты: агенты не подают их как данность</span>
              </div>
              {profile.blind_spots.map((item: BlindSpot) => (
                <article key={item.id} className={`xray-card${item.status === 'rejected' ? ' xray-card--muted' : ''}`}>
                  <div className="xray-card__top">
                    <span className="xray-card__id">{item.id}</span>
                    <span className="tag">{item.domain}</span>
                    <span className={`tag${item.status === 'confirmed' ? ' tag--good' : item.status === 'rejected' ? ' tag--danger' : ' tag--dim'}`}>
                      {BLIND_STATUS_LABEL[item.status]}
                    </span>
                    <span className="tag tag--dim">{percent(item.confidence)}</span>
                  </div>

                  {editingId === item.id ? (
                    editingBox(() => saveBlind(item), 'Как звучит это подозрение по-вашему')
                  ) : (
                    <p className="xray-card__text">{item.hypothesis}</p>
                  )}

                  <div className="xray-card__actions">
                    <button type="button" className="btn btn--ghost btn--small" onClick={() => startEdit(item, item.hypothesis)}>
                      редактировать
                    </button>
                    <button type="button" className="btn btn--ghost btn--small" disabled={busyId !== null || item.status === 'confirmed'} onClick={() => setStatus('blind_spots', item.id, 'confirmed')}>
                      подтвердить
                    </button>
                    <button type="button" className="btn btn--ghost btn--small" disabled={busyId !== null || item.status === 'rejected'} onClick={() => setStatus('blind_spots', item.id, 'rejected')}>
                      отклонить
                    </button>
                    <button type="button" className="btn btn--ghost btn--small btn--danger" disabled={busyId !== null} onClick={() => remove('blind_spots', item.id)}>
                      удалить
                    </button>
                  </div>
                </article>
              ))}
              {profile.blind_spots.length === 0 && <p className="xray__empty">Слепых зон нет.</p>}
            </div>
          )}
        </div>

        <footer className="xray__foot">
          <span className="xray__foot-note">
            Профиль обновляется автоматически после каждой сессии (Агент 5). Здесь — ручная правка: она имеет приоритет над
            выводами системы.
          </span>
          <div className="xray__foot-actions">
            <button type="button" className="btn btn--ghost btn--small" onClick={() => void load()} disabled={loading}>
              {loading ? 'обновляю…' : 'обновить'}
            </button>
            <button
              type="button"
              className={`btn btn--small ${confirmReset ? 'btn--danger' : 'btn--ghost'}`}
              disabled={busyId === 'reset'}
              onClick={() => void resetMemory()}
              title={mode === 'fresh' ? 'Создать пустой профиль заново' : 'Вернуть демо-профиль к seed-файлу'}
            >
              {busyId === 'reset'
                ? 'сбрасываю…'
                : confirmReset
                  ? 'точно сбросить?'
                  : mode === 'fresh'
                    ? 'сбросить чистый профиль'
                    : 'вернуть демо-профиль'}
            </button>
          </div>
        </footer>
      </section>
    </div>
  )
}
