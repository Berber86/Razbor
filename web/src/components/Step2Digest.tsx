import { SLICE_LABELS, weightPercent } from '../lib/swarm-labels'
import type { DiagnosisSummary, ProbeStep, SwarmHypothesis } from '../types'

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
 * Top-3 выживших, причина остановки и полный лог зондов.
 */
export function Step2Digest({ summary, swarm, probes, hypothesesCount }: Props) {
  const winners = summary.winner_ids
    .map((id) => swarm.find((hypothesis) => hypothesis.id === id))
    .filter((hypothesis): hypothesis is SwarmHypothesis => Boolean(hypothesis))
    .slice(0, 3)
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
          в топе <b>{winners.length}</b>
        </span>
        <span>
          причина <b>{STATUS_LABEL[summary.status]}</b>
        </span>
      </div>

      <p className="digest__reason">{summary.reason}</p>

      <ol className="digest__winners">
        {winners.map((hypothesis) => (
          <li key={hypothesis.id}>
            <span className="digest__id">{hypothesis.id}</span>
            <span className="digest__title">{hypothesis.title}</span>
            <span className="digest__slice">{SLICE_LABELS[hypothesis.slice]}</span>
            <span className="digest__weight">{weightPercent(hypothesis.weight)}</span>
          </li>
        ))}
      </ol>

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
                  {step.probe.probe_type === 'direct_fork' ? 'развилка' : 'карточки'}
                </span>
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
