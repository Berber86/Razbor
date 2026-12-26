import type { SessionFile } from '../types'

interface Props {
  session: SessionFile
}

const URGENCY_LABEL: Record<string, string> = {
  low: 'срок не задан',
  medium: 'срок размыт',
  high: 'срок — недели',
  critical: 'срок — дни',
}

/**
 * Результат Шага 1 не выбрасываем: он свёрнут в блок над рабочей зоной зондов
 * и раскрывается одним кликом, если нужно свериться с собранным контекстом.
 */
export function ContextPeek({ session }: Props) {
  const payload = session.final_context_payload
  if (!payload) return null

  const constraints = payload.confirmed_constraints ?? []
  const facts = payload.profile_facts_in_play ?? []
  const unknowns = payload.remaining_unknowns ?? []
  const notProvided = payload.not_provided ?? []

  return (
    <details className="peek">
      <summary className="peek__summary">
        <span className="peek__kicker">шаг 1 · собранный контекст</span>
        <span className="peek__line">{payload.situation_framing}</span>
        <span className="peek__meta">
          {constraints.length} огранич. · {facts.length} фактов профиля · {unknowns.length} белых пятен
        </span>
        <span className="peek__chev">раскрыть</span>
      </summary>

      <div className="peek__body">
        <div className="tag-row">
          <span className="tag">{payload.domain}</span>
          <span className="tag tag--warn">{URGENCY_LABEL[payload.urgency] ?? payload.urgency}</span>
          <span className="tag tag--dim">тупик: {payload.stuck_type}</span>
          {payload.domain_tags.map((tag) => (
            <span key={tag} className="tag tag--dim">
              {tag}
            </span>
          ))}
        </div>

        {constraints.length > 0 && (
          <div className="peek__section">
            <h4>подтверждённые ограничения</h4>
            <ul>
              {constraints.map((item) => (
                <li key={item.parameter_id}>
                  <span className="peek__dim">{item.chip_group_label ?? item.parameter}</span>{' '}
                  {item.answers.length > 0
                    ? item.answers.join(' · ')
                    : item.status === 'not_provided'
                      ? 'не указано — неизвестность, не ноль'
                      : 'ответа нет'}
                </li>
              ))}
            </ul>
          </div>
        )}

        {notProvided.length > 0 && (
          <div className="peek__section">
            <h4>пропущено в калибровке</h4>
            <ul>
              {notProvided.map((item) => (
                <li key={`${item.kind}-${item.field}`}>
                  <span className="peek__dim">{item.parameter}</span> — {item.meaning}
                </li>
              ))}
            </ul>
          </div>
        )}

        {facts.length > 0 && (
          <div className="peek__section">
            <h4>факты профиля в игре</h4>
            <ul>
              {facts.map((fact) => (
                <li key={`${fact.layer}-${fact.id}`}>
                  {fact.headline}
                  <span className="peek__dim"> — {fact.why_it_matters}</span>
                </li>
              ))}
            </ul>
          </div>
        )}

        {unknowns.length > 0 && (
          <div className="peek__section">
            <h4>что ещё неизвестно</h4>
            <ul>
              {unknowns.map((item) => (
                <li key={item}>{item}</li>
              ))}
            </ul>
          </div>
        )}

        {session.raw_query && <blockquote className="query-echo query-echo--small">{session.raw_query}</blockquote>}
      </div>
    </details>
  )
}
