import { useCallback, useEffect, useState } from 'react'
import { api, ApiError } from '../api'
import type {
  AssetAndSuperpower,
  AssetCategory,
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
  onClose: () => void
  /** после сброса памяти App сбрасывает текущую сессию: старые диффы больше не актуальны */
  onProfileReset: () => void
  /** любая ручная правка: обновить счётчики памяти в шапке и зеркало браузера */
  onProfileChanged: () => void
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
  { layer: 'assets_and_superpowers', label: 'Активы и суперсилы', hint: 'сильные стороны с доказательствами' },
]

const ASSET_CATEGORY_LABEL: Record<AssetCategory, string> = {
  skill: 'навык',
  traction: 'трекшн',
  resilience: 'резерв прочности',
  resource: 'ресурс',
  network: 'связи и сеть',
}

interface AssetDraft {
  category: AssetCategory
  asset: string
  leverage_potential: string
  evidence: string
  confidence: number
}

const EMPTY_ASSET_DRAFT: AssetDraft = {
  category: 'skill',
  asset: '',
  leverage_potential: '',
  evidence: '',
  confidence: 0.8,
}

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
 * «Память»: прозрачный доступ ко всем пяти слоям памяти.
 * Любая правка сразу пишется в профиль (PATCH/DELETE/POST) и возвращается новым снимком.
 */
export function ProfileXray({ open, onClose, onProfileReset, onProfileChanged }: Props) {
  const [profile, setProfile] = useState<ProfileView | null>(null)
  const [tab, setTab] = useState<MemoryLayer>('life_nuances')
  const [loading, setLoading] = useState(false)
  const [busyId, setBusyId] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)

  const [query, setQuery] = useState('')
  const [editingId, setEditingId] = useState<string | null>(null)
  const [draft, setDraft] = useState('')
  const [draftImpact, setDraftImpact] = useState<ImpactWeight>('medium')
  const [draftCategory, setDraftCategory] = useState<LifeCategory>('finance')
  const [draftTtlDays, setDraftTtlDays] = useState('')
  const [draftConfidence, setDraftConfidence] = useState(0.8)
  const [draftDomain, setDraftDomain] = useState('')

  const [contradictionDraft, setContradictionDraft] = useState({
    declared: '',
    observed_pattern: '',
    defense_mechanism: '',
    resistance_level: 0.5,
  })

  const [adding, setAdding] = useState(false)
  const [newFact, setNewFact] = useState('')
  const [newCategory, setNewCategory] = useState<LifeCategory>('finance')
  const [newImpact, setNewImpact] = useState<ImpactWeight>('high')
  const [newTtl, setNewTtl] = useState('')
  const [confirmReset, setConfirmReset] = useState(false)

  const [addingAsset, setAddingAsset] = useState(false)
  const [assetDraft, setAssetDraft] = useState<AssetDraft>(EMPTY_ASSET_DRAFT)
  const [newAsset, setNewAsset] = useState<AssetDraft>(EMPTY_ASSET_DRAFT)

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
      setQuery('')
      setEditingId(null)
      setAdding(false)
      setAddingAsset(false)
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
    onProfileChanged()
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

  const startNuanceEdit = (item: LifeNuance) => {
    setEditingId(item.id)
    setDraft(item.fact)
    setDraftImpact(item.impact_weight)
    setDraftCategory(item.category)
    setDraftTtlDays('')
    setAdding(false)
  }

  const startTraitEdit = (item: Trait) => {
    setEditingId(item.id)
    setDraft(item.label)
    setDraftConfidence(item.confidence)
    setAdding(false)
  }

  const startBlindEdit = (item: BlindSpot) => {
    setEditingId(item.id)
    setDraft(item.hypothesis)
    setDraftDomain(item.domain)
    setDraftConfidence(item.confidence)
    setAdding(false)
  }

  const startContradictionEdit = (item: Contradiction) => {
    setEditingId(item.id)
    setContradictionDraft({
      declared: item.declared,
      observed_pattern: item.observed_pattern,
      defense_mechanism: item.defense_mechanism,
      resistance_level: item.resistance_level,
    })
    setAdding(false)
  }

  const saveNuance = (item: LifeNuance) =>
    run(item.id, async () => {
      const result = await api.patchProfileItem('life_nuances', item.id, {
        fact: draft,
        impact_weight: draftImpact,
        ...(draftCategory !== item.category ? { category: draftCategory } : {}),
        ...(draftTtlDays ? { ttl_days: Number(draftTtlDays) } : {}),
        verified_by_user: true,
      })
      setEditingId(null)
      return result
    })

  const saveTrait = (item: Trait) =>
    run(item.id, async () => {
      const result = await api.patchProfileItem('traits_and_cognitive', item.id, {
        label: draft,
        confidence: draftConfidence,
      })
      setEditingId(null)
      return result
    })

  const saveBlind = (item: BlindSpot) =>
    run(item.id, async () => {
      const result = await api.patchProfileItem('blind_spots', item.id, {
        hypothesis: draft,
        domain: draftDomain,
        confidence: draftConfidence,
      })
      setEditingId(null)
      return result
    })

  const saveContradiction = (item: Contradiction) =>
    run(item.id, async () => {
      const result = await api.patchProfileItem('contradictions_and_defenses', item.id, {
        declared: contradictionDraft.declared,
        observed_pattern: contradictionDraft.observed_pattern,
        defense_mechanism: contradictionDraft.defense_mechanism,
        resistance_level: contradictionDraft.resistance_level,
      })
      setEditingId(null)
      return result
    })

  const startAssetEdit = (item: AssetAndSuperpower) => {
    setEditingId(item.id)
    setAssetDraft({
      category: item.category,
      asset: item.asset,
      leverage_potential: item.leverage_potential,
      evidence: item.evidence,
      confidence: item.confidence,
    })
    setAdding(false)
    setAddingAsset(false)
  }

  const saveAsset = (item: AssetAndSuperpower) =>
    run(item.id, async () => {
      const result = await api.patchProfileItem('assets_and_superpowers', item.id, {
        asset_category: assetDraft.category,
        asset: assetDraft.asset.trim(),
        leverage_potential: assetDraft.leverage_potential.trim(),
        evidence: assetDraft.evidence.trim(),
        confidence: assetDraft.confidence,
      })
      setEditingId(null)
      return result
    })

  const createAsset = () =>
    run('new-asset', async () => {
      const result = await api.createAsset({
        category: newAsset.category,
        asset: newAsset.asset.trim(),
        leverage_potential: newAsset.leverage_potential.trim(),
        evidence: newAsset.evidence.trim(),
        confidence: newAsset.confidence,
      })
      setAddingAsset(false)
      setNewAsset(EMPTY_ASSET_DRAFT)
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
    assets_and_superpowers: profile?.assets_and_superpowers.length ?? 0,
  }
  const totalItems = Object.values(counts).reduce((sum, value) => sum + value, 0)
  const expiredFacts = profile?.life_nuances.filter((item) => item.is_expired).length ?? 0

  const needle = query.trim().toLowerCase()
  const matches = (...parts: (string | null | undefined)[]) =>
    !needle || parts.some((part) => (part ?? '').toLowerCase().includes(needle))
  const visibleFacts =
    profile?.life_nuances.filter((item) =>
      matches(item.fact, CATEGORY_LABEL[item.category], IMPACT_LABEL[item.impact_weight], item.id),
    ) ?? []
  const visibleTraits =
    profile?.traits_and_cognitive.filter((item) => matches(item.label, item.id)) ?? []
  const visibleContradictions =
    profile?.contradictions_and_defenses.filter((item) =>
      matches(item.declared, item.observed_pattern, item.defense_mechanism, item.id),
    ) ?? []
  const visibleBlindSpots =
    profile?.blind_spots.filter((item) => matches(item.domain, item.hypothesis, item.id)) ?? []
  const visibleAssets =
    profile?.assets_and_superpowers.filter((item) =>
      matches(item.asset, item.leverage_potential, item.evidence, ASSET_CATEGORY_LABEL[item.category], item.id),
    ) ?? []

  const assetForm = (
    draft: AssetDraft,
    update: (patch: Partial<AssetDraft>) => void,
    onSave: () => void,
    onCancel: () => void,
    saveLabel: string,
  ) => (
    <div className="xray__new xray-asset-form">
      <div className="xray__new-row">
        <label className="xray__field">
          <span>категория</span>
          <select
            value={draft.category}
            onChange={(event) => update({ category: event.target.value as AssetCategory })}
          >
            {(Object.keys(ASSET_CATEGORY_LABEL) as AssetCategory[]).map((key) => (
              <option key={key} value={key}>
                {ASSET_CATEGORY_LABEL[key]}
              </option>
            ))}
          </select>
        </label>
        <label className="xray__field xray__field--narrow">
          <span>уверенность, %</span>
          <input
            type="number"
            min={0}
            max={100}
            step={5}
            value={Math.round(draft.confidence * 100)}
            onChange={(event) =>
              update({ confidence: Math.min(1, Math.max(0, Number(event.target.value) / 100)) })
            }
          />
        </label>
      </div>
      <label className="xray__field">
        <span>суть актива</span>
        <textarea
          className="xray__textarea"
          rows={2}
          value={draft.asset}
          autoFocus
          placeholder="Что именно умеет или имеет человек — без оценки личности"
          onChange={(event) => update({ asset: event.target.value })}
        />
      </label>
      <label className="xray__field">
        <span>рычаг применения</span>
        <textarea
          className="xray__textarea"
          rows={2}
          value={draft.leverage_potential}
          placeholder="Как этот актив использовать в текущей ситуации"
          onChange={(event) => update({ leverage_potential: event.target.value })}
        />
      </label>
      <label className="xray__field">
        <span>доказательство</span>
        <textarea
          className="xray__textarea"
          rows={2}
          value={draft.evidence}
          placeholder="Цифра, срок, чужое действие или дословная цитата: 30 показов, 3 пользователя, 0 оплат"
          onChange={(event) => update({ evidence: event.target.value })}
        />
      </label>
      <div className="xray__edit-actions">
        <button
          type="button"
          className="btn btn--primary btn--small"
          disabled={
            draft.asset.trim().length < 4 ||
            draft.leverage_potential.trim().length < 4 ||
            draft.evidence.trim().length < 4 ||
            busyId !== null
          }
          onClick={onSave}
        >
          {saveLabel}
        </button>
        <button type="button" className="btn btn--ghost btn--small" onClick={onCancel}>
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
            <span className="kicker">память профиля · 5 слоёв</span>
            <h2 className="xray__title" id="xray-title">
              Ваша память
            </h2>
            <p className="xray__lede">
              Всё, на что опираются агенты. Любую запись можно поправить, продлить или удалить: правка сохраняется
              сразу и переживает следующие сессии.
            </p>
          </div>
          <div className="xray__head-side">
            <span className="badge badge--live">личный профиль</span>
            <span className="badge badge--ghost">
              обновлено {dateLabel(profile?.updated_at ?? null)}
            </span>
            <button type="button" className="xray__close" onClick={onClose} aria-label="Закрыть память профиля">
              ✕
            </button>
          </div>
        </header>

        <div className="xray__summary">
          <span className="xray__summary-item">
            <b>{totalItems}</b> записей
          </span>
          <span className="xray__summary-item">
            <b>{counts.life_nuances}</b> фактов
          </span>
          <span className={`xray__summary-item${expiredFacts > 0 ? ' xray__summary-item--warn' : ''}`}>
            <b>{expiredFacts}</b> устарело
          </span>
          <span className="xray__summary-hint">
            {expiredFacts > 0
              ? 'Устаревший факт можно продлить одной кнопкой «подтвердить актуальность».'
              : 'Поиск работает по текущему слою. Пустая память — это нормально: она пополняется после сессий.'}
          </span>
        </div>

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

        <div className="xray__search">
          <input
            type="search"
            value={query}
            placeholder="Поиск по текущему слою: факт, паттерн, домен, актив…"
            aria-label="Поиск по памяти"
            onChange={(event) => setQuery(event.target.value)}
          />
          {query && (
            <button type="button" className="btn btn--ghost btn--small" onClick={() => setQuery('')}>
              сбросить
            </button>
          )}
        </div>

        <div className="xray__body">
          {loading && !profile && <p className="xray__empty">читаю профиль…</p>}

          {profile && tab === 'life_nuances' && (
            <div className="xray__list">
              <div className="xray__toolbar">
                <span className="xray__count">
                  {needle ? `${visibleFacts.length} из ${profile.life_nuances.length}` : profile.life_nuances.length} фактов · актуальны {profile.life_nuances.filter((item) => !item.is_expired).length}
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

              {profile.life_nuances.length === 0 && (
                <p className="xray__empty">
                  Фактов пока нет. Нажмите «добавить факт» или проведите сессию — агенты заполнят память сами.
                </p>
              )}
              {needle && visibleFacts.length === 0 && profile.life_nuances.length > 0 && (
                <p className="xray__empty">По запросу «{query}» в этом слое ничего не найдено.</p>
              )}

              {visibleFacts.map((item) => (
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
                      <textarea
                        className="xray__textarea"
                        rows={2}
                        value={draft}
                        autoFocus
                        placeholder="Факт без оценок и прогнозов"
                        onChange={(event) => setDraft(event.target.value)}
                      />
                      <div className="xray__new-row">
                        <label className="xray__field">
                          <span>категория</span>
                          <select
                            value={draftCategory}
                            onChange={(event) => setDraftCategory(event.target.value as LifeCategory)}
                          >
                            {(Object.keys(CATEGORY_LABEL) as LifeCategory[]).map((key) => (
                              <option key={key} value={key}>
                                {CATEGORY_LABEL[key]}
                              </option>
                            ))}
                          </select>
                        </label>
                        <label className="xray__field">
                          <span>вес</span>
                          <select
                            value={draftImpact}
                            onChange={(event) => setDraftImpact(event.target.value as ImpactWeight)}
                          >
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
                            value={draftTtlDays}
                            inputMode="numeric"
                            placeholder="не менять"
                            onChange={(event) => setDraftTtlDays(event.target.value.replace(/\D/g, '').slice(0, 4))}
                          />
                        </label>
                      </div>
                      <div className="xray__edit-actions">
                        <button
                          type="button"
                          className="btn btn--primary btn--small"
                          disabled={draft.trim().length < 3 || busyId !== null}
                          onClick={() => saveNuance(item)}
                        >
                          сохранить
                        </button>
                        <button type="button" className="btn btn--ghost btn--small" onClick={() => setEditingId(null)}>
                          отмена
                        </button>
                      </div>
                    </div>
                  ) : (
                    <p className="xray-card__text">{item.fact}</p>
                  )}

                  <div className="xray-card__actions">
                    <button type="button" className="btn btn--ghost btn--small" onClick={() => startNuanceEdit(item)}>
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
                <span className="xray__count">
                  {needle ? `${visibleTraits.length} из ${profile.traits_and_cognitive.length}` : profile.traits_and_cognitive.length} паттернов
                </span>
                <span className="xray__hint">уверенность ниже 50% — ещё догадка, выше 80% — система опирается как на факт</span>
              </div>
              {needle && visibleTraits.length === 0 && profile.traits_and_cognitive.length > 0 && (
                <p className="xray__empty">По запросу «{query}» паттернов не найдено.</p>
              )}
              {visibleTraits.map((item: Trait) => (
                <article key={item.id} className="xray-card">
                  <div className="xray-card__top">
                    <span className="xray-card__id">{item.id}</span>
                    <span className={`tag${item.source === 'user_edited' ? ' tag--good' : ''}`}>
                      {item.source === 'user_edited' ? 'правка пользователя' : 'выведено системой'}
                    </span>
                    <span className="tag tag--dim">подтверждений: {item.evidence_count}</span>
                  </div>

                  {editingId === item.id ? (
                    <div className="xray__edit">
                      <textarea
                        className="xray__textarea"
                        rows={2}
                        value={draft}
                        autoFocus
                        placeholder="Как сформулировать паттерн по-вашему"
                        onChange={(event) => setDraft(event.target.value)}
                      />
                      <label className="xray__field xray__field--inline">
                        <span>уверенность, %</span>
                        <input
                          type="number"
                          min={0}
                          max={100}
                          step={5}
                          value={Math.round(draftConfidence * 100)}
                          onChange={(event) =>
                            setDraftConfidence(Math.min(1, Math.max(0, Number(event.target.value) / 100)))
                          }
                        />
                      </label>
                      <div className="xray__edit-actions">
                        <button
                          type="button"
                          className="btn btn--primary btn--small"
                          disabled={draft.trim().length < 3 || busyId !== null}
                          onClick={() => saveTrait(item)}
                        >
                          сохранить
                        </button>
                        <button type="button" className="btn btn--ghost btn--small" onClick={() => setEditingId(null)}>
                          отмена
                        </button>
                      </div>
                    </div>
                  ) : (
                    <p className="xray-card__text">{item.label}</p>
                  )}

                  <div className="xray-bar" title={`уверенность ${percent(item.confidence)}`}>
                    <span className="xray-bar__fill" style={{ width: `${Math.round(item.confidence * 100)}%` }} />
                    <span className="xray-bar__label">{percent(item.confidence)}</span>
                  </div>

                  <div className="xray-card__actions">
                    <button type="button" className="btn btn--ghost btn--small" onClick={() => startTraitEdit(item)}>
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
              {profile.traits_and_cognitive.length === 0 && (
                <p className="xray__empty">Паттернов пока нет: они появляются после сессий, когда система видит повторяющееся поведение.</p>
              )}
            </div>
          )}

          {profile && tab === 'contradictions_and_defenses' && (
            <div className="xray__list">
              <div className="xray__toolbar">
                <span className="xray__count">
                  {needle ? `${visibleContradictions.length} из ${profile.contradictions_and_defenses.length}` : profile.contradictions_and_defenses.length} расхождений
                </span>
                <span className="xray__hint">resistance — насколько система считает это защитой, а не случайностью</span>
              </div>
              {needle && visibleContradictions.length === 0 && profile.contradictions_and_defenses.length > 0 && (
                <p className="xray__empty">По запросу «{query}» расхождений не найдено.</p>
              )}
              {visibleContradictions.map((item: Contradiction) => (
                <article key={item.id} className={`xray-card${item.status !== 'active' ? ' xray-card--muted' : ''}`}>
                  <div className="xray-card__top">
                    <span className="xray-card__id">{item.id}</span>
                    <span className={`tag${item.status === 'resolved' ? ' tag--good' : item.status === 'rejected_by_user' ? ' tag--danger' : ' tag--warn'}`}>
                      {item.status === 'active' ? 'активно' : item.status === 'resolved' ? 'решено' : 'ошибочный вывод'}
                    </span>
                    <span className="tag tag--dim">случаев: {item.evidence_count}</span>
                  </div>
                  {editingId === item.id ? (
                    <div className="xray__edit xray-edit-stack">
                      <label className="xray__field">
                        <span>декларирует</span>
                        <textarea
                          className="xray__textarea"
                          rows={2}
                          value={contradictionDraft.declared}
                          onChange={(event) =>
                            setContradictionDraft((current) => ({ ...current, declared: event.target.value }))
                          }
                        />
                      </label>
                      <label className="xray__field">
                        <span>делает на самом деле</span>
                        <textarea
                          className="xray__textarea"
                          rows={2}
                          value={contradictionDraft.observed_pattern}
                          onChange={(event) =>
                            setContradictionDraft((current) => ({ ...current, observed_pattern: event.target.value }))
                          }
                        />
                      </label>
                      <label className="xray__field">
                        <span>защитный механизм</span>
                        <textarea
                          className="xray__textarea"
                          rows={2}
                          value={contradictionDraft.defense_mechanism}
                          onChange={(event) =>
                            setContradictionDraft((current) => ({ ...current, defense_mechanism: event.target.value }))
                          }
                        />
                      </label>
                      <label className="xray__field xray__field--inline">
                        <span>сопротивление, %</span>
                        <input
                          type="number"
                          min={0}
                          max={100}
                          step={5}
                          value={Math.round(contradictionDraft.resistance_level * 100)}
                          onChange={(event) =>
                            setContradictionDraft((current) => ({
                              ...current,
                              resistance_level: Math.min(1, Math.max(0, Number(event.target.value) / 100)),
                            }))
                          }
                        />
                      </label>
                      <div className="xray__edit-actions">
                        <button
                          type="button"
                          className="btn btn--primary btn--small"
                          disabled={
                            contradictionDraft.declared.trim().length < 3 ||
                            contradictionDraft.observed_pattern.trim().length < 3 ||
                            contradictionDraft.defense_mechanism.trim().length < 3 ||
                            busyId !== null
                          }
                          onClick={() => saveContradiction(item)}
                        >
                          сохранить
                        </button>
                        <button type="button" className="btn btn--ghost btn--small" onClick={() => setEditingId(null)}>
                          отмена
                        </button>
                      </div>
                    </div>
                  ) : (
                    <>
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
                    </>
                  )}
                  <div className="xray-card__actions">
                    <button type="button" className="btn btn--ghost btn--small" onClick={() => startContradictionEdit(item)}>
                      редактировать
                    </button>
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
              {profile.contradictions_and_defenses.length === 0 && (
                <p className="xray__empty">Расхождений не зафиксировано — это не ошибка: слой заполняется, когда слова и поведение расходятся.</p>
              )}
            </div>
          )}

          {profile && tab === 'blind_spots' && (
            <div className="xray__list">
              <div className="xray__toolbar">
                <span className="xray__count">
                  {needle ? `${visibleBlindSpots.length} из ${profile.blind_spots.length}` : profile.blind_spots.length} зон
                </span>
                <span className="xray__hint">это гипотезы, а не факты: агенты не подают их как данность</span>
              </div>
              {needle && visibleBlindSpots.length === 0 && profile.blind_spots.length > 0 && (
                <p className="xray__empty">По запросу «{query}» слепых зон не найдено.</p>
              )}
              {visibleBlindSpots.map((item: BlindSpot) => (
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
                    <div className="xray__edit">
                      <label className="xray__field">
                        <span>домен</span>
                        <input
                          className="xray__input"
                          value={draftDomain}
                          placeholder="Например: карьера, деньги, отношения"
                          onChange={(event) => setDraftDomain(event.target.value)}
                        />
                      </label>
                      <textarea
                        className="xray__textarea"
                        rows={2}
                        value={draft}
                        autoFocus
                        placeholder="Как звучит это подозрение по-вашему"
                        onChange={(event) => setDraft(event.target.value)}
                      />
                      <label className="xray__field xray__field--inline">
                        <span>уверенность, %</span>
                        <input
                          type="number"
                          min={0}
                          max={100}
                          step={5}
                          value={Math.round(draftConfidence * 100)}
                          onChange={(event) =>
                            setDraftConfidence(Math.min(1, Math.max(0, Number(event.target.value) / 100)))
                          }
                        />
                      </label>
                      <div className="xray__edit-actions">
                        <button
                          type="button"
                          className="btn btn--primary btn--small"
                          disabled={draft.trim().length < 3 || draftDomain.trim().length < 2 || busyId !== null}
                          onClick={() => saveBlind(item)}
                        >
                          сохранить
                        </button>
                        <button type="button" className="btn btn--ghost btn--small" onClick={() => setEditingId(null)}>
                          отмена
                        </button>
                      </div>
                    </div>
                  ) : (
                    <p className="xray-card__text">{item.hypothesis}</p>
                  )}

                  <div className="xray-card__actions">
                    <button type="button" className="btn btn--ghost btn--small" onClick={() => startBlindEdit(item)}>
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
              {profile.blind_spots.length === 0 && (
                <p className="xray__empty">Слепых зон нет: система пока не нашла непроверенных догадок.</p>
              )}
            </div>
          )}

          {profile && tab === 'assets_and_superpowers' && (
            <div className="xray__list">
              <div className="xray__toolbar">
                <span className="xray__count">
                  {needle ? `${visibleAssets.length} из ${profile.assets_and_superpowers.length}` : profile.assets_and_superpowers.length} активов
                </span>
                <span className="xray__hint">
                  только доказанные сильные стороны: пустые комплименты система не записывает
                </span>
                <button
                  type="button"
                  className="btn btn--primary btn--small"
                  onClick={() => {
                    setAddingAsset((value) => !value)
                    setEditingId(null)
                    setNewAsset(EMPTY_ASSET_DRAFT)
                  }}
                >
                  + Добавить актив
                </button>
              </div>

              {addingAsset &&
                assetForm(
                  newAsset,
                  (patch) => setNewAsset((current) => ({ ...current, ...patch })),
                  createAsset,
                  () => setAddingAsset(false),
                  'добавить актив',
                )}

              {needle && visibleAssets.length === 0 && profile.assets_and_superpowers.length > 0 && (
                <p className="xray__empty">По запросу «{query}» активов не найдено.</p>
              )}

              {profile.assets_and_superpowers.length === 0 && !addingAsset && (
                <p className="xray__empty">
                  Активов пока нет. Агент 5 добавит их, когда в сессии появится проверяемый факт: навык, цифры отклика
                  рынка, резерв прочности, готовый ресурс или связи.
                </p>
              )}

              {visibleAssets.map((item) => (
                <article key={item.id} className="xray-card xray-asset">
                  <div className="xray-card__top">
                    <span className="xray-card__id">{item.id}</span>
                    <span className="tag tag--asset">{ASSET_CATEGORY_LABEL[item.category]}</span>
                    <span className={`tag${item.source === 'user_edited' ? ' tag--good' : ' tag--dim'}`}>
                      {item.source === 'user_edited' ? 'правка пользователя' : 'выведено системой'}
                    </span>
                    <span className="tag tag--dim">обновлён {dateLabel(item.last_updated)}</span>
                  </div>

                  {editingId === item.id ? (
                    assetForm(
                      assetDraft,
                      (patch) => setAssetDraft((current) => ({ ...current, ...patch })),
                      () => saveAsset(item),
                      () => setEditingId(null),
                      'сохранить актив',
                    )
                  ) : (
                    <>
                      <p className="xray-card__text xray-asset__name">{item.asset}</p>
                      <div className="xray-asset__block">
                        <span className="xray-split__label">рычаг применения</span>
                        <p className="xray-card__text">{item.leverage_potential || '—'}</p>
                      </div>
                      <div className="xray-asset__block xray-asset__evidence">
                        <span className="xray-split__label">доказательство</span>
                        <p className="xray-card__text">{item.evidence || '—'}</p>
                      </div>
                      <div className="xray-bar xray-bar--asset" title={`уверенность ${percent(item.confidence)}`}>
                        <span className="xray-bar__fill" style={{ width: `${Math.round(item.confidence * 100)}%` }} />
                        <span className="xray-bar__label">уверенность {percent(item.confidence)}</span>
                      </div>
                    </>
                  )}

                  <div className="xray-card__actions">
                    <button
                      type="button"
                      className="btn btn--ghost btn--small"
                      onClick={() => startAssetEdit(item)}
                    >
                      редактировать
                    </button>
                    <button
                      type="button"
                      className="btn btn--ghost btn--small btn--danger"
                      disabled={busyId !== null}
                      onClick={() => remove('assets_and_superpowers', item.id)}
                    >
                      удалить
                    </button>
                  </div>
                </article>
              ))}
            </div>
          )}
        </div>

        <footer className="xray__foot">
          <span className="xray__foot-note">
            Профиль обновляется автоматически после каждой сессии (Агент 5). Здесь — ручная правка всех пяти слоёв: она
            имеет приоритет над выводами системы.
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
              title="Создать пустую память заново: все записи будут удалены"
            >
              {busyId === 'reset' ? 'сбрасываю…' : confirmReset ? 'точно стереть память?' : 'стереть память'}
            </button>
          </div>
        </footer>
      </section>
    </div>
  )
}
