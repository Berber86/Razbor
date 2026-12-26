import { useMemo, useState } from 'react'
import type { Completeness, ConstraintEntry, ProfileFactInPlay, SessionFile } from '../types'

interface Props {
  session: SessionFile
  onReset: () => void
}

const STUCK_LABEL: Record<string, string> = {
  choice_between_options: 'выбор между опциями',
  execution_stall: 'исполнение стоит',
  no_clarity: 'нет ясности',
  fear_block: 'блок страха',
  negotiation_conflict: 'переговоры / конфликт',
  resource_exhaustion: 'истощение ресурса',
  avoidance: 'уклонение',
}

const LAYER_LABEL: Record<string, string> = {
  life_nuances: 'обстоятельство',
  traits_and_cognitive: 'паттерн',
  contradictions_and_defenses: 'расхождение',
  blind_spots: 'слепая зона',
}

const IMPACT_LABEL: Record<string, string> = {
  critical: 'критично',
  important: 'важно',
  nice_to_know: 'полезно',
}

function formatTime(iso: string): string {
  try {
    return new Date(iso).toLocaleTimeString('ru-RU', { hour: '2-digit', minute: '2-digit', second: '2-digit' })
  } catch {
    return iso
  }
}

function Meter({ completeness }: { completeness: Completeness }) {
  return (
    <div className={`meter meter--${completeness.level}`}>
      <div className="meter__top">
        <span>полнота контекста</span>
        <span className="meter__value">{completeness.score}%</span>
      </div>
      <div className="meter__track">
        <div className="meter__fill" style={{ width: `${Math.max(completeness.score, 2)}%` }} />
      </div>
      <p className="meter__summary">{completeness.summary}</p>
    </div>
  )
}

function Constraint({ entry }: { entry: ConstraintEntry }) {
  return (
    <li className={entry.answered ? 'constraint' : 'constraint constraint--empty'}>
      <div className="constraint__head">
        <span className="constraint__parameter">{entry.chip_group_label ?? entry.parameter}</span>
        <span className={`badge ${entry.source === 'profile' ? 'badge--profile' : 'badge--calib'}`}>
          {entry.source === 'profile' ? 'из профиля' : entry.answered ? 'калибровка' : 'без ответа'}
        </span>
      </div>
      {entry.answered ? (
        <div className="tag-row">
          {entry.answers.map((answer) => (
            <span key={answer} className="tag tag--value">
              {answer}
            </span>
          ))}
        </div>
      ) : (
        <p className="constraint__empty">{entry.note ?? 'пользователь не ответил'}</p>
      )}
      {entry.note && entry.answered && <p className="constraint__note">{entry.note}</p>}
    </li>
  )
}

function ProfileCard({ fact }: { fact: ProfileFactInPlay }) {
  return (
    <li className={fact.stale ? 'profile-fact profile-fact--stale' : 'profile-fact'}>
      <div className="profile-fact__head">
        <span className="profile-fact__id">{fact.id}</span>
        <span className="profile-fact__layer">{LAYER_LABEL[fact.layer] ?? fact.layer}</span>
        {fact.weight && <span className="profile-fact__weight">{fact.weight}</span>}
        {fact.stale && <span className="badge badge--danger">срок истёк</span>}
      </div>
      <p className="profile-fact__headline">{fact.headline}</p>
      {fact.detail && <p className="profile-fact__detail">{fact.detail}</p>}
      <p className="profile-fact__why">{fact.why_it_matters}</p>
    </li>
  )
}

export function InspectorScreen({ session, onReset }: Props) {
  const payload = session.final_context_payload
  const extraction = session.initial_extraction
  const [rawOpen, setRawOpen] = useState(false)
  const [copied, setCopied] = useState(false)

  const rawJson = useMemo(() => JSON.stringify(session, null, 2), [session])

  if (!payload || !extraction) {
    return (
      <section className="screen">
        <p>Сессия не содержит итогового контекста.</p>
        <button className="btn btn--primary" onClick={onReset}>
          Новая проверка
        </button>
      </section>
    )
  }

  const copyRaw = async () => {
    try {
      await navigator.clipboard.writeText(rawJson)
      setCopied(true)
      window.setTimeout(() => setCopied(false), 1800)
    } catch {
      setCopied(false)
    }
  }

  const downloadRaw = () => {
    const blob = new Blob([rawJson], { type: 'application/json' })
    const url = URL.createObjectURL(blob)
    const link = document.createElement('a')
    link.href = url
    link.download = `${session.session_id}.json`
    link.click()
    URL.revokeObjectURL(url)
  }

  const calibration = payload.confirmed_constraints.filter((c) => c.source === 'calibration')
  const profileConstraints = payload.confirmed_constraints.filter((c) => c.source === 'profile')
  // новые сессии: рамка реальности отделена от калибровки; старые — считаем из answered
  const frame = payload.verified_constraints ?? payload.confirmed_constraints.filter((c) => c.answered)
  const admissions = payload.self_reported_admissions ?? extraction.self_reported_admissions ?? []
  const anomalies = payload.structural_anomalies ?? extraction.structural_anomalies ?? []

  return (
    <section className="screen screen--result">
      <div className="screen__head">
        <span className="kicker">03 — инспектор контекста</span>
        <div className="screen__title-row">
          <h1 className="screen__title">Сессия зафиксирована</h1>
          <button className="btn btn--ghost btn--small" onClick={onReset}>
            Новая проверка
          </button>
        </div>
        <div className="meta-line">
          <span>
            id <b>{session.session_id}</b>
          </span>
          <span>
            файл <b>data/sessions/{session.session_id}.json</b>
          </span>
          {session.llm && (
            <span>
              llm <b>{session.llm.mode}</b>
              {session.llm.provider ? ` · ${session.llm.provider}` : ''} · {session.llm.model}
              {session.llm.response_format ? ` · ${session.llm.response_format}` : ''} · {session.llm.latency_ms} мс
            </span>
          )}
        </div>
      </div>

      <Meter completeness={payload.completeness} />

      {payload.completeness.skipped && (
        <div className="notice notice--warn">
          Калибровка пропущена. Параметры реальности не подтверждены — в контексте они помечены как белые пятна, а не как
          допущения по умолчанию.
        </div>
      )}

      <div className="card card--framing">
        <div className="card__head">
          <span className="card__title">сборка ситуации</span>
          <div className="tag-row">
            <span className="tag">{payload.domain}</span>
            <span className="tag tag--warn">{STUCK_LABEL[payload.stuck_type] ?? payload.stuck_type}</span>
            {payload.domain_tags.map((tag) => (
              <span key={tag} className="tag tag--dim">
                {tag}
              </span>
            ))}
          </div>
        </div>
        <p className="framing">{payload.situation_framing}</p>
      </div>

      <div className="card card--framing">
        <div className="card__head">
          <span className="card__title">рамка реальности</span>
          <span className="card__hint">{frame.length} фактов · 100%, не гипотезы</span>
        </div>
        <ul className="constraints">
          {frame.map((entry) => (
            <Constraint key={`frame-${entry.parameter_id}`} entry={entry} />
          ))}
        </ul>

        {anomalies.length > 0 && (
          <>
            <div className="subhead">структурные аномалии · цель первого среза</div>
            <ul className="anomalies">
              {anomalies.map((item) => (
                <li key={item.id} className="anomaly">
                  <span className={`severity severity--${item.severity}`}>{item.severity}</span>
                  <div>
                    <p className="anomaly__text">{item.anomaly}</p>
                    <p className="anomaly__why">{item.why_it_matters}</p>
                  </div>
                </li>
              ))}
            </ul>
          </>
        )}

        {admissions.length > 0 && (
          <>
            <div className="subhead">уже названо вслух · не продавать как открытие</div>
            <ul className="facts">
              {admissions.map((item) => (
                <li key={item.thesis}>
                  «{item.thesis}»<span className="facts__hint"> — {item.evidence}</span>
                </li>
              ))}
            </ul>
          </>
        )}
      </div>

      <div className="grid">
        <article className="card card--full">
          <div className="card__head">
            <span className="card__title">исходный запрос</span>
            <span className="card__hint">дословно, без правок</span>
          </div>
          <blockquote className="query-echo">{session.raw_query}</blockquote>
          {extraction.explicit_facts.length > 0 && (
            <div className="facts">
              <span className="facts__label">что сказано прямо</span>
              <ul>
                {extraction.explicit_facts.map((fact) => (
                  <li key={fact}>{fact}</li>
                ))}
              </ul>
            </div>
          )}
        </article>

        <article className="card card--full">
          <div className="card__head">
            <span className="card__title">что считано между строк</span>
            <span className="card__hint">{payload.linguistic_flags.length} маркера</span>
          </div>
          <ul className="markers">
            {payload.linguistic_flags.map((marker) => (
              <li key={`${marker.kind}-${marker.quote}`} className="marker">
                <div className="marker__head">
                  <span className={`severity severity--${marker.severity}`}>{marker.severity}</span>
                  <span className="marker__label">{marker.label}</span>
                  <span className="marker__kind">{marker.kind}</span>
                </div>
                <p className="marker__quote">«{marker.quote}»</p>
                <p className="marker__read">{marker.read}</p>
              </li>
            ))}
          </ul>

          {payload.contradictions_in_play.length > 0 && (
            <div className="contradictions">
              <span className="contradictions__label">расхождения с профилем</span>
              {payload.contradictions_in_play.map((item) => (
                <div key={item.profile_ref} className="contradiction">
                  <span className="contradiction__ref">{item.profile_ref}</span>
                  <div className="contradiction__pair">
                    <p>
                      <span className="contradiction__tag">заявлено</span> {item.declared}
                    </p>
                    <p>
                      <span className="contradiction__tag">наблюдалось</span> {item.observed}
                    </p>
                  </div>
                  <p className="contradiction__note">{item.note}</p>
                </div>
              ))}
            </div>
          )}
        </article>

        <article className="card">
          <div className="card__head">
            <span className="card__title">нюансы из профиля</span>
            <span className="card__hint">{payload.profile_facts_in_play.length} фактов</span>
          </div>
          {payload.profile_facts_in_play.length > 0 ? (
            <ul className="profile-facts">
              {payload.profile_facts_in_play.map((fact) => (
                <ProfileCard key={`${fact.layer}-${fact.id}`} fact={fact} />
              ))}
            </ul>
          ) : (
            <p className="empty-note">Профиль не дал релевантных фактов для этого запроса.</p>
          )}
        </article>

        <article className="card">
          <div className="card__head">
            <span className="card__title">параметры калибровки</span>
            <span className="card__hint">
              {calibration.filter((c) => c.answered).length} / {calibration.length}
            </span>
          </div>
          <ul className="constraints">
            {calibration.map((entry) => (
              <Constraint key={entry.parameter_id} entry={entry} />
            ))}
          </ul>
          {profileConstraints.length > 0 && (
            <>
              <div className="subhead">подтянуто из профиля</div>
              <ul className="constraints">
                {profileConstraints.map((entry) => (
                  <Constraint key={entry.parameter_id} entry={entry} />
                ))}
              </ul>
            </>
          )}
        </article>

        <article className="card">
          <div className="card__head">
            <span className="card__title">открытые ответы</span>
            <span className="card__hint">зонды в слепую зону</span>
          </div>
          <ul className="open-answers">
            {payload.open_answers.map((item) => (
              <li key={item.question_id} className={item.answer ? 'open-answer' : 'open-answer open-answer--empty'}>
                <p className="open-answer__question">{item.question}</p>
                <p className="open-answer__probe">проверяет: {item.probes}</p>
                <p className="open-answer__answer">
                  {item.answer ?? <span className="open-answer__skipped">— нет ответа —</span>}
                </p>
                <p className="open-answer__read">{item.read}</p>
              </li>
            ))}
          </ul>
        </article>

        <article className="card">
          <div className="card__head">
            <span className="card__title">остались белые пятна</span>
            <span className="card__hint">{payload.remaining_unknowns.length}</span>
          </div>
          {payload.remaining_unknowns.length > 0 ? (
            <ul className="unknowns">
              {payload.remaining_unknowns.map((unknown) => (
                <li key={unknown}>
                  <span className="unknowns__mark">?</span>
                  {unknown}
                </li>
              ))}
            </ul>
          ) : (
            <p className="empty-note">Все критические параметры закрыты.</p>
          )}

          <div className="subhead">пробелы, которые агент 1 увидел в запросе</div>
          <ul className="gaps">
            {extraction.context_gaps.map((gap) => (
              <li key={gap.id} className="gap">
                <div className="gap__head">
                  <span className={`impact impact--${gap.impact}`}>{IMPACT_LABEL[gap.impact] ?? gap.impact}</span>
                  <span className="gap__text">{gap.gap}</span>
                </div>
                <p className="gap__why">{gap.why_it_matters}</p>
              </li>
            ))}
          </ul>
        </article>

        <article className="card card--full">
          <div className="card__head">
            <span className="card__title">заметки для следующего этапа</span>
            <span className="card__hint">handoff</span>
          </div>
          <ul className="notes">
            {payload.handoff_notes.map((note) => (
              <li key={note}>{note}</li>
            ))}
          </ul>
        </article>
      </div>

      <div className="raw">
        <div className="raw__head">
          <button className="btn btn--ghost btn--small" onClick={() => setRawOpen((prev) => !prev)}>
            {rawOpen ? 'Скрыть сырой JSON' : 'Показать сырой JSON'}
          </button>
          <div className="raw__tools">
            <button className="btn btn--ghost btn--small" onClick={copyRaw}>
              {copied ? 'Скопировано' : 'Копировать'}
            </button>
            <button className="btn btn--ghost btn--small" onClick={downloadRaw}>
              Скачать .json
            </button>
          </div>
        </div>
        {rawOpen && <pre className="raw__pre">{rawJson}</pre>}
      </div>

      <div className="journal">
        <div className="card__head">
          <span className="card__title">журнал сессии</span>
          <span className="card__hint">пишется пошагово</span>
        </div>
        <ol className="journal__list">
          {session.events.map((event, index) => (
            <li key={`${event.step}-${index}`} className="journal__item">
              <span className="journal__time">{formatTime(event.at)}</span>
              <span className="journal__step">{event.step}</span>
              <span className="journal__note">{event.note}</span>
            </li>
          ))}
        </ol>
      </div>

      <div className="result-actions">
        <button className="btn btn--primary" onClick={onReset}>
          Новая проверка <span aria-hidden>↺</span>
        </button>
      </div>
    </section>
  )
}
