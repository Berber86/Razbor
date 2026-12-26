import {
  PROBE_TYPE_LABELS,
  SLICE_LABELS,
  SLICE_ORDER,
  VERDICT_LABELS,
  confirmedFactors,
  weightDelta,
  weightPercent,
} from '../lib/swarm-labels'
import type { DiagnosisSummary, ProbeStep, SwarmHypothesis } from '../types'

interface Props {
  swarm: SwarmHypothesis[]
  summary: DiagnosisSummary
  probes: ProbeStep[]
  hypothesesCount: number
  onReset: () => void
}

const STATUS_LABEL: Record<DiagnosisSummary['status'], string> = {
  completed_early: 'остановлено досрочно',
  max_probes_reached: 'исчерпан лимит зондов',
}

/**
 * Конечный экран Итерации 2 — «Итог отсечения»:
 * все подтверждённые факторы, сгруппированные по срезам, причина остановки и лог пройденных зондов.
 * Уверенности независимы: подтверждённых факторов может быть несколько одновременно.
 */
export function DiagnosisScreen({ swarm, summary, probes, hypothesesCount, onReset }: Props) {
  const eliminated = swarm.filter((h) => h.status === 'eliminated').length
  const alive = swarm.length - eliminated
  const confirmed = confirmedFactors(swarm)
  const groups = SLICE_ORDER.map((slice) => ({
    slice,
    items: confirmed.filter((hypothesis) => hypothesis.slice === slice),
  })).filter((group) => group.items.length > 0)
  const maxConfidence = confirmed[0]?.weight ?? 1

  return (
    <section className="screen screen--diagnosis">
      <div className="screen__head">
        <div className="screen__title-row">
          <span className="kicker">04 — итог роя</span>
          <span className="badge badge--ghost">{STATUS_LABEL[summary.status]}</span>
        </div>
        <h1 className="screen__title">Отсечение завершено.</h1>
        <p className="screen__lede">{summary.reason}</p>
      </div>

      <div className="diag__stats">
        <span>
          гипотез на входе <b>{hypothesesCount}</b>
        </span>
        <span>
          зондов <b>{summary.probes_used}</b>
        </span>
        <span>
          отсечено <b>{eliminated}</b>
        </span>
        <span>
          подтверждено <b>{confirmed.length}</b>
        </span>
        <span>
          живых версий <b>{alive}</b>
        </span>
      </div>

      <h2 className="diag__h2">Подтверждённые факторы</h2>
      {groups.length > 0 ? (
        <div className="diag__groups">
          {groups.map((group) => (
            <section key={group.slice} className="diag__group">
              <h3 className="diag__group-head">
                <span>{SLICE_LABELS[group.slice]}</span>
                <span className="diag__group-count">{group.items.length} confirmed</span>
              </h3>
              <ol className="diag__winners">
                {group.items.map((hypothesis) => (
                  <li key={hypothesis.id} className="diag__winner">
                    <span className="diag__rank">{hypothesis.id}</span>
                    <div className="diag__winner-body">
                      <div className="diag__winner-head">
                        <h3>
                          {hypothesis.title}
                          {hypothesis.is_mutated && <span className="tag tag--new">NEW</span>}
                        </h3>
                        <span className="diag__weight">{weightPercent(hypothesis.weight)}</span>
                      </div>
                      <div className="diag__bar" aria-hidden>
                        <span
                          style={{ width: `${Math.min(100, (hypothesis.weight / Math.max(maxConfidence, 0.01)) * 100)}%` }}
                        />
                      </div>
                      <p>{hypothesis.description}</p>
                      <div className="tag-row">
                        <span className="tag tag--dim">{SLICE_LABELS[hypothesis.slice]}</span>
                        <span className="tag">{hypothesis.id}</span>
                        <span className={`delta delta--${hypothesis.weight >= hypothesis.previous_weight ? 'up' : 'down'}`}>
                          {weightDelta(hypothesis.weight, hypothesis.previous_weight)} к прошлому шагу
                        </span>
                      </div>
                    </div>
                  </li>
                ))}
              </ol>
            </section>
          ))}
        </div>
      ) : (
        <p className="screen__lede">
          Подтверждённых факторов нет: уверенность верхних версий осталась в зоне неопределённости.
        </p>
      )}

      <h2 className="diag__h2">Лог зондов</h2>
      <ol className="diag__log">
        {probes.map((step) => {
          const picked = step.probe.options.filter((opt) => step.answer.option_ids.includes(opt.id)).map((opt) => opt.label)
          return (
            <li key={step.step} className="diag__log-item">
              <div className="diag__log-head">
                <span className="diag__log-step">зонд {step.step}</span>
                <span className="tag tag--dim">{PROBE_TYPE_LABELS[step.probe.probe_type]}</span>
                {step.model_miss && <span className="tag tag--dim">промах модели</span>}
                {step.mutated_ids && step.mutated_ids.length > 0 && (
                  <span className="tag tag--new">мутация роя: {step.mutated_ids.join(', ')}</span>
                )}
              </div>
              <p className="diag__log-q">{step.probe.question}</p>
              <p className="diag__log-a">
                <span className="peek__dim">ответ:</span>{' '}
                {step.answer.nothing_fits ? 'всё мимо' : picked.length > 0 ? picked.join(' + ') : 'свободный текст'}
                {step.answer.free_text ? ` — «${step.answer.free_text}»` : ''}
              </p>
              <p className="diag__log-read">{step.read}</p>
              {step.weight_updates.length > 0 && (
                <ul className="readback__deltas">
                  {step.weight_updates.map((update) => (
                    <li key={update.hypothesis_id}>
                      <span className="readback__id">{update.hypothesis_id}</span>
                      <span
                        className={
                          update.multiplier > 1 ? 'delta delta--up' : update.multiplier < 1 ? 'delta delta--down' : 'delta'
                        }
                      >
                        {weightDelta(update.weight_after, update.weight_before)}
                      </span>
                      <span className="readback__verdict">
                        {update.eliminated ? 'отсечена' : VERDICT_LABELS[update.verdict]}
                      </span>
                    </li>
                  ))}
                </ul>
              )}
            </li>
          )
        })}
      </ol>

      <div className="diag__actions">
        <button type="button" className="btn btn--primary" onClick={onReset}>
          новая сессия
        </button>
        <p className="screen__lede diag__note">
          Следующий шаг — пространство решений: 2–3 маршрута с честной ценой, затем досье под выбранный.
        </p>
      </div>
    </section>
  )
}
