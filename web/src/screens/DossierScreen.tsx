import { DossierBlockCard } from '../components/DossierBlockCard'
import { MemorySync } from '../components/MemorySync'
import { ParadoxDigest } from '../components/ParadoxDigest'
import { Step2Digest } from '../components/Step2Digest'
import { StrategyDigest } from '../components/StrategyDigest'
import { weightPercent } from '../lib/swarm-labels'
import type {
  DiagnosisSummary,
  Dossier,
  DossierAction,
  MemoryConsolidation,
  ParadoxFunnel,
  ProbeStep,
  StrategySpace,
  SwarmHypothesis,
} from '../types'

interface Props {
  dossier: Dossier
  summary: DiagnosisSummary
  swarm: SwarmHypothesis[]
  probes: ProbeStep[]
  hypothesesCount: number
  paradoxFunnel?: ParadoxFunnel | null
  strategySpace?: StrategySpace | null
  busyBlock: string | null
  memory: MemoryConsolidation | null
  memoryUnsynced: number
  memoryBusy: boolean
  memoryError: string | null
  onReact: (blockId: string, action: DossierAction, note: string | null) => void
  onMemorySync: () => void
  onReset: () => void
}

/**
 * Шаг 3: стратегическое досье. Слева — 3–5 блоков по плану Радара, с тредами уточнений,
 * над ними свёрнутый итог Шага 2, справа (в App) — радар гипотез.
 */
export function DossierScreen({
  dossier,
  summary,
  swarm,
  probes,
  hypothesesCount,
  paradoxFunnel = null,
  strategySpace = null,
  busyBlock,
  memory,
  memoryUnsynced,
  memoryBusy,
  memoryError,
  onReact,
  onMemorySync,
  onReset,
}: Props) {
  const confirmed = dossier.blocks.filter((block) => block.feedback === 'hit').length
  const challenged = dossier.blocks.filter((block) => block.feedback === 'challenged').length
  const interactions = dossier.blocks.reduce((total, block) => total + block.interactions.length, 0)
  const rewritten = dossier.blocks.filter((block) => block.interactions.some((item) => item.updated_content)).length
  const top = summary.winner_ids
    .map((id) => swarm.find((hypothesis) => hypothesis.id === id))
    .filter((hypothesis): hypothesis is SwarmHypothesis => Boolean(hypothesis))
    .slice(0, 3)

  return (
    <section className="screen screen--dossier">
      <div className="screen__head">
        <div className="screen__title-row">
          <span className="kicker">06 — стратегическое досье</span>
          <span className="badge badge--ghost">агент 4 · tough strategist</span>
        </div>
        <h1 className="screen__title">Рентген ситуации.</h1>
        {dossier.strategist_note && <p className="screen__lede">{dossier.strategist_note}</p>}
      </div>

      <div className="dossier__stats">
        <span>
          блоков <b>{dossier.blocks.length}</b>
        </span>
        <span>
          подтверждено <b>{confirmed}</b>
        </span>
        <span>
          оспорено <b>{challenged}</b>
        </span>
        <span>
          уточнений <b>{interactions}</b>
        </span>
        {rewritten > 0 && (
          <span>
            переписано после возражений <b>{rewritten}</b>
          </span>
        )}
      </div>

      <ParadoxDigest funnel={paradoxFunnel} />

      <StrategyDigest strategySpace={strategySpace} />

      <details className="peek dossier__digest">
        <summary className="peek__summary">
          <span className="peek__kicker">шаг 2 · итог отсечения</span>
          <span className="peek__line">
            {top.map((hypothesis) => `${hypothesis.id} «${hypothesis.title}» ${weightPercent(hypothesis.weight)}`).join(' · ') ||
              'рой не дал лидера'}
          </span>
          <span className="peek__meta">
            зондов {summary.probes_used} · {summary.status === 'completed_early' ? 'досрочно' : 'по лимиту'}
          </span>
          <span className="peek__chev">раскрыть</span>
        </summary>
        <div className="peek__body">
          <Step2Digest summary={summary} swarm={swarm} probes={probes} hypothesesCount={hypothesesCount} />
        </div>
      </details>

      <div className="dossier__blocks">
        {dossier.blocks.map((block, index) => (
          <DossierBlockCard
            key={block.id}
            block={block}
            index={index}
            busy={busyBlock === block.id}
            onReact={(action, note) => onReact(block.id, action, note)}
          />
        ))}
      </div>

      <MemorySync
        consolidation={memory}
        unsynced={memoryUnsynced}
        busy={memoryBusy}
        error={memoryError}
        onSync={onMemorySync}
      />

      <div className="dossier__actions">
        <button type="button" className="btn btn--primary" onClick={onReset}>
          новая сессия
        </button>
        <p className="screen__lede dossier__note">
          Все реакции сохранены в файле сессии. «Рентген профиля» в шапке показывает, что система запомнила, и позволяет
          поправить любую запись.
        </p>
      </div>
    </section>
  )
}
