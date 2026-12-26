import { useEffect, useState } from 'react'
import type { DiagnosisSummary, RouteFeasibility, StrategySpace } from '../types'

interface Props {
  space: StrategySpace | null
  diagnosis: DiagnosisSummary
  busy: boolean
  onGenerate: () => void
  onSelect: (routeId: 'R1' | 'R2' | 'R3', note: string | null) => void
}

const VERDICT_LABELS: Record<RouteFeasibility, string> = {
  viable_now: 'Выполним сейчас',
  requires_blocker_zero: 'Требует Блокера 0',
  high_tail_risk: 'Высокий риск',
}

const VERDICT_HINTS: Record<RouteFeasibility, string> = {
  viable_now: 'Стартует при текущих фактах, без снятия Блокера 0.',
  requires_blocker_zero: 'Пока не снят физический блокер, маршрут не исполним.',
  high_tail_risk: 'Технически выполним, но один плохой исход не компенсируется средним выигрышем.',
}

/**
 * Этап 05: пространство решений. Не советует «правильный» маршрут, а показывает
 * честную цену каждого и требует явного выбора до сборки досье.
 */
export function RoutesScreen({ space, diagnosis, busy, onGenerate, onSelect }: Props) {
  const [selected, setSelected] = useState<'R1' | 'R2' | 'R3' | null>(space?.selected_route_id ?? null)
  const [note, setNote] = useState(space?.user_route_note ?? '')

  useEffect(() => {
    setSelected(space?.selected_route_id ?? null)
    setNote(space?.user_route_note ?? '')
  }, [space?.selected_route_id, space?.user_route_note])

  if (!space || space.routes.length === 0) {
    return (
      <section className="screen screen--routes">
        <div className="screen__head">
          <span className="kicker">05 — маршруты</span>
          <h1 className="screen__title">Пространство решений ещё не собрано.</h1>
          <p className="screen__lede">
            Диагностика завершена: {diagnosis.reason} Дальше — 2–3 принципиально разных маршрута, а не
            три редакции одного совета.
          </p>
        </div>
        <div className="routes-empty">
          <p>
            Strategy_Architect соберёт маршруты из подтверждённых факторов, жёстких ограничений и полного
            профиля. Досье не начнётся, пока маршрут не выбран.
          </p>
          <button type="button" className="btn btn--primary" disabled={busy} onClick={onGenerate}>
            {busy ? 'собираю маршруты…' : 'Построить маршруты →'}
          </button>
        </div>
      </section>
    )
  }

  return (
    <section className="screen screen--routes">
      <div className="screen__head">
        <div className="screen__title-row">
          <span className="kicker">05 — маршруты</span>
          <span className="badge badge--ghost">solution space &amp; trade-offs</span>
        </div>
        <h1 className="screen__title">Выбери ставку, а не формулировку.</h1>
        <p className="screen__lede">
          Маршруты отличаются тем, что именно ставится на кон. Цена и хвостовой риск написаны честно:
          реальная угроза здесь не называется паранойей. Досье и 48-часовой рычаг будут построены под
          выбранный маршрут.
        </p>
      </div>

      <div className="routes-hard">
        <div className="routes-hard__head">
          <span className="routes-hard__icon" aria-hidden>
            ⛔
          </span>
          <div>
            <h2>Жёсткие ограничения</h2>
            <p>Это нельзя списать на страх: физика, безопасность, право и обязательства.</p>
          </div>
        </div>
        {space.hard_constraints_summary.length > 0 ? (
          <ul className="routes-hard__list">
            {space.hard_constraints_summary.map((line) => (
              <li key={line}>{line}</li>
            ))}
          </ul>
        ) : (
          <p className="routes-hard__empty">
            Ограничения явно не названы — это неизвестность, а не безопасный ноль.
          </p>
        )}
      </div>

      <div className="routes-grid">
        {space.routes.map((route) => {
          const active = selected === route.id
          return (
            <button
              key={route.id}
              type="button"
              className={`route-card route-card--${route.feasibility_verdict}${active ? ' route-card--active' : ''}`}
              aria-pressed={active}
              disabled={busy}
              onClick={() => setSelected(route.id)}
            >
              <div className="route-card__top">
                <span className="route-card__id">{route.id}</span>
                <span className={`route-badge route-badge--${route.feasibility_verdict}`}>
                  {VERDICT_LABELS[route.feasibility_verdict]}
                </span>
              </div>
              <h2 className="route-card__title">{route.title}</h2>
              <div className="route-card__section">
                <span className="route-card__label">Механизм</span>
                <p>{route.core_mechanism}</p>
              </div>
              <div className="route-card__section">
                <span className="route-card__label">Что покупает</span>
                <p>{route.what_it_buys}</p>
              </div>
              <div className="route-card__section">
                <span className="route-card__label">Честная цена и риски</span>
                <p>{route.honest_cost_and_risks}</p>
              </div>
              <div className="route-card__section">
                <span className="route-card__label">Условие старта</span>
                <p>{route.first_condition}</p>
              </div>
              <span className="route-card__hint">{VERDICT_HINTS[route.feasibility_verdict]}</span>
              <span className="route-card__pick">{active ? 'выбрано ✓' : 'выбрать этот маршрут'}</span>
            </button>
          )
        })}
      </div>

      <div className="routes-action">
        <label className="routes-note">
          <span>Уточнение или условие к выбранному маршруту (необязательно)</span>
          <textarea
            value={note}
            maxLength={1200}
            rows={3}
            placeholder="Например: начать с локального шага, но без нового кредита; или: сначала закрыть вопрос с жильём"
            disabled={busy}
            onChange={(event) => setNote(event.target.value)}
          />
        </label>
        <div className="routes-action__row">
          <p className="routes-action__status">
            {selected
              ? `Выбран ${selected}. Досье будет построено только под него.`
              : 'Выбери один маршрут — без выбора досье не строится.'}
          </p>
          <button
            type="button"
            className="btn btn--primary"
            disabled={busy || !selected}
            onClick={() => selected && onSelect(selected, note.trim() || null)}
          >
            {busy ? 'строю досье…' : 'Построить досье и рычаг под этот маршрут →'}
          </button>
        </div>
      </div>
    </section>
  )
}
