import { PROBE_TYPE_LABELS, SLICE_LABELS, SLICE_ORDER, confirmedFactors, weightPercent } from '../lib/swarm-labels'
import type { DiagnosisSummary, ProbeStep, SwarmHypothesis, SwarmSlice } from '../types'

interface Props {
  summary: DiagnosisSummary
  swarm: SwarmHypothesis[]
  probes: ProbeStep[]
  hypothesesCount: number
}

const STATUS_LABEL: Record<DiagnosisSummary['status'], string> = {
  completed_early: 'остановлено досрочно',
  max_probes_reached: 'исчерпан лимит зондов',
}

/**
 * Компактный итог Шага 2 для аккордеона над досье:
 * все подтверждённые факторы по срезам, причина остановки и полный лог зондов.
 * Искусственного Top-3 больше нет: подтверждённых факторов может быть несколько сразу.
 */
export function Step2Digest({ summary, swarm, probes, hypothesesCount }: Props) {
  const confirmed = confirmedFactors(swarm)
  const groups = SLICE_ORDER.map((slice: SwarmSlice) => ({
    slice,
    items: confirmed.filter((hypothesis) => hypothesis.slice === slice),
  })).filter((group) => group.items.length > 0)
  const eliminated = swarm.filter((hypothesis) => hypothesis.status === 'eliminated').length

  return (
    <div className="digest">
      <div className="diag__stats">
        <span>
          гипотез <b>{hypothesesCount}</b>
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
          причина <b>{STATUS_LABEL[summary.status]}</b>
        </span>
      </div>

      <p className="digest__reason">{summary.reason}</p>

      {groups.length > 0 ? (
        <div className="digest__groups">
          {groups.map((group) => (
            <section key={group.slice} className="digest__group">
              <h3 className="digest__group-head">
                <span>{SLICE_LABELS[group.slice]}</span>
                <span className="digest__group-count">{group.items.length}</span>
              </h3>
              <ol className="digest__winners">
                {group.items.map((hypothesis) => (
                  <li key={hypothesis.id}>
                    <span className="digest__id">{hypothesis.id}</span>
                    <span className="digest__title">
                      {hypothesis.title}
                      {hypothesis.is_mutated && <span className="tag tag--new">NEW</span>}
                    </span>
                    <span className="digest__slice">{SLICE_LABELS[hypothesis.slice]}</span>
                    <span className="digest__weight">{weightPercent(hypothesis.weight)}</span>
                  </li>
                ))}
              </ol>
            </section>
          ))}
        </div>
      ) : (
        <p className="screen__lede diag__note">
          Подтверждённых факторов нет: верх роя остался в зоне неопределённости — досье опирается на живые версии.
        </p>
      )}

      <ol className="diag__log">
        {probes.map((step) => {
          const picked = step.probe.options
            .filter((option) => step.answer.option_ids.includes(option.id))
            .map((option) => option.label)
          return (
            <li key={step.step} className="diag__log-item">
              <div className="diag__log-head">
                <span className="diag__log-step">зонд {step.step}</span>
                <span className="tag tag--dim">
                  {PROBE_TYPE_LABELS[step.probe.probe_type]}
                </span>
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
            </li>
          )
        })}
      </ol>
    </div>
  )
}
