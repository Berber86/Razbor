import type { ParadoxFunnel, ParadoxRound } from '../types'

interface Props {
  funnel: ParadoxFunnel | null | undefined
}

function answeredRounds(rounds: ParadoxRound[]): ParadoxRound[] {
  return rounds.filter((round) =>
    round.paradoxes.some((item) => item.selected_options.length > 0 || Boolean(item.free_text?.trim())),
  )
}

/**
 * Итог воронки парадоксов для экрана досье: вскрытые истины, закрытые аномалии и полный лог
 * вопросов/чекбоксов/дословных ответов. Свёрнут по умолчанию, как и итог зондов.
 */
export function ParadoxDigest({ funnel }: Props) {
  if (!funnel || funnel.rounds.length === 0) return null
  const resolved = funnel.resolved_anomalies ?? []
  const rounds = answeredRounds(funnel.rounds)
  const truths = funnel.synthesized_truths ?? []
  const firstTruth = truths[0] ?? resolved[0]?.resolved_fact ?? 'воронка закрыта без вскрытых истин'

  return (
    <details className="peek dossier__digest">
      <summary className="peek__summary">
        <span className="peek__kicker">этап 03 · итог парадоксов</span>
        <span className="peek__line">{firstTruth}</span>
        <span className="peek__meta">
          раундов {funnel.rounds.length} · истин {truths.length} · закрыто аномалий {resolved.length}
        </span>
        <span className="peek__chev">раскрыть</span>
      </summary>
      <div className="peek__body">
        <div className="digest">
          <div className="diag__stats">
            <span>
              раундов <b>{funnel.rounds.length}</b>
            </span>
            <span>
              истин <b>{truths.length}</b>
            </span>
            <span>
              закрыто аномалий <b>{resolved.length}</b>
            </span>
            <span>
              статус <b>{funnel.status === 'skipped' ? 'остановлена досрочно' : 'пройдена'}</b>
            </span>
          </div>

          {truths.length > 0 && (
            <section className="digest__truths">
              <h3 className="digest__group-head">
                <span>что вскрылось</span>
                <span className="digest__group-count">{truths.length}</span>
              </h3>
              <ol className="digest__winners">
                {truths.map((truth) => (
                  <li key={truth} className="digest__truth">
                    {truth}
                  </li>
                ))}
              </ol>
            </section>
          )}

          {resolved.length > 0 && (
            <section className="digest__resolved">
              <h3 className="digest__group-head">
                <span>закрытые аномалии</span>
                <span className="digest__group-count">{resolved.length}</span>
              </h3>
              <ul>
                {resolved.map((item) => (
                  <li key={item.id}>
                    <span className="digest__resolved-mark" aria-hidden>
                      ✓
                    </span>
                    <span>
                      <b>{item.anomaly}</b>
                      <span className="digest__resolved-fact">{item.resolved_fact}</span>
                    </span>
                  </li>
                ))}
              </ul>
            </section>
          )}

          <ol className="diag__log">
            {rounds.map((round) => (
              <li key={round.round_number} className="diag__log-item">
                <div className="diag__log-head">
                  <span className="diag__log-step">раунд {round.round_number}</span>
                  <span className="tag tag--dim">{round.title}</span>
                  <span className="tag tag--dim">{round.paradoxes.length} вопроса</span>
                </div>
                {round.paradoxes.map((paradox) => (
                  <div key={paradox.id} className="paradox-log__item">
                    <p className="diag__log-q">{paradox.question}</p>
                    {paradox.selected_options.length > 0 && (
                      <p className="diag__log-a">
                        <span className="peek__dim">чекбоксы:</span>{' '}
                        {paradox.selected_options.join(' + ')}
                      </p>
                    )}
                    {paradox.free_text && (
                      <p className="paradox-log__verbatim">
                        <span className="tag tag--new">VERBATIM_USER_FACT</span> «{paradox.free_text}»
                      </p>
                    )}
                    {paradox.selected_options.length === 0 && !paradox.free_text && (
                      <p className="diag__log-a peek__dim">без ответа</p>
                    )}
                  </div>
                ))}
              </li>
            ))}
          </ol>
          {rounds.length === 0 && <p className="screen__lede diag__note">Ответов в парадоксах нет.</p>}
        </div>
      </div>
    </details>
  )
}
