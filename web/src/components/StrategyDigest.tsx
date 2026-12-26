import type { StrategySpace } from '../types'

const VERDICT_LABELS: Record<string, string> = {
  viable_now: 'выполним сейчас',
  requires_blocker_zero: 'требует Блокера 0',
  high_tail_risk: 'высокий риск',
}

interface Props {
  strategySpace?: StrategySpace | null
}

/**
 * Этап 05 в досье: компактный аккордеон, а не баннер на полэкрана.
 * В свёрнутом виде видно, какой маршрут выбран и что дописал человек.
 */
export function StrategyDigest({ strategySpace = null }: Props) {
  const selected =
    strategySpace?.routes.find((route) => route.id === strategySpace.selected_route_id) ?? null
  if (!strategySpace || !selected) return null

  return (
    <details className="peek dossier__digest strategy-digest">
      <summary className="peek__summary">
        <span className="peek__kicker">этап 05 · выбранный маршрут</span>
        <span className="peek__line">
          <b className="strategy-digest__id">{selected.id}</b> «{selected.title}»
        </span>
        <span className="peek__meta">
          {VERDICT_LABELS[selected.feasibility_verdict] ?? selected.feasibility_verdict}
        </span>
        {strategySpace.user_route_note && (
          <span className="strategy-digest__summary-note" title={strategySpace.user_route_note}>
            уточнение: «{strategySpace.user_route_note}»
          </span>
        )}
        <span className="peek__chev">раскрыть</span>
      </summary>

      <div className="peek__body">
        <div className="strategy-digest__selected">
          <div className="strategy-digest__head">
            <span className="strategy-digest__id">{selected.id}</span>
            <div>
              <b>{selected.title}</b>
              <span className="strategy-digest__verdict">
                {VERDICT_LABELS[selected.feasibility_verdict] ?? selected.feasibility_verdict}
              </span>
            </div>
          </div>
          <div className="strategy-digest__grid">
            <div>
              <h4>механизм</h4>
              <p>{selected.core_mechanism}</p>
            </div>
            <div>
              <h4>что покупает</h4>
              <p>{selected.what_it_buys}</p>
            </div>
            <div>
              <h4>честная цена</h4>
              <p>{selected.honest_cost_and_risks}</p>
            </div>
            <div>
              <h4>условие старта</h4>
              <p>{selected.first_condition}</p>
            </div>
          </div>
          {strategySpace.user_route_note && (
            <blockquote className="strategy-digest__note">
              <span>твоё уточнение к маршруту</span>
              «{strategySpace.user_route_note}»
            </blockquote>
          )}
        </div>

        {strategySpace.hard_constraints_summary.length > 0 && (
          <div className="peek__section">
            <h4>жёсткие ограничения, о которые проверяется маршрут</h4>
            <ul>
              {strategySpace.hard_constraints_summary.map((line) => (
                <li key={line}>{line}</li>
              ))}
            </ul>
          </div>
        )}

        <div className="peek__section">
          <h4>развилка целиком</h4>
          <ul className="strategy-digest__routes">
            {strategySpace.routes.map((route) => (
              <li
                key={route.id}
                className={route.id === selected.id ? 'strategy-digest__route is-selected' : 'strategy-digest__route'}
              >
                <div className="strategy-digest__route-head">
                  <span className="strategy-digest__id">{route.id}</span>
                  <b>{route.title}</b>
                  <em>{VERDICT_LABELS[route.feasibility_verdict] ?? route.feasibility_verdict}</em>
                </div>
                <p>{route.core_mechanism}</p>
              </li>
            ))}
          </ul>
        </div>
      </div>
    </details>
  )
}
