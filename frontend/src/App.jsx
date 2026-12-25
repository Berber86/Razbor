import { useEffect, useMemo, useRef, useState } from 'react';
import { calibrateSession, getHealth, getSession, startSession } from './api.js';

const EXAMPLE_QUERY =
  'Не знаю, что делать: меня заставляют работать сверхурочно, я должен терпеть, но сил уже нет. Всё бесит, ничего не могу решить.';

function urgencyClass(level) {
  if (level === 'critical') return 'u-critical';
  if (level === 'high') return 'u-high';
  if (level === 'medium') return 'u-medium';
  return 'u-low';
}

function ChipLabel({ group, optionId }) {
  const opt = group?.options?.find((o) => o.id === optionId);
  return <span>{opt ? opt.label : optionId}</span>;
}

export default function App() {
  const [stage, setStage] = useState('input'); // input | calibration | inspector
  const [query, setQuery] = useState('');
  const [sessionId, setSessionId] = useState(null);
  const [extraction, setExtraction] = useState(null);
  const [schema, setSchema] = useState(null);
  const [payload, setPayload] = useState(null);

  const [selected, setSelected] = useState({}); // groupId -> id | [ids]
  const [answers, setAnswers] = useState({}); // questionId -> text

  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [mockMode, setMockMode] = useState(null);
  const [showJson, setShowJson] = useState(false);
  const [copied, setCopied] = useState(false);
  const textareaRef = useRef(null);

  // --- health + restore session on load ---
  useEffect(() => {
    getHealth()
      .then((h) => setMockMode(h.use_mock_llm))
      .catch(() => setMockMode(null));

    const savedId = localStorage.getItem('razbor.sessionId');
    if (savedId) {
      getSession(savedId)
        .then((s) => {
          if (s.final_context_payload) {
            setSessionId(s.session_id);
            setPayload(s.final_context_payload);
            setStage('inspector');
          } else if (s.initial_extraction && s.calibration_schema) {
            setSessionId(s.session_id);
            setQuery(s.raw_query || '');
            setExtraction(s.initial_extraction);
            setSchema(s.calibration_schema);
            setStage('calibration');
          }
        })
        .catch(() => localStorage.removeItem('razbor.sessionId'));
    }
    textareaRef.current?.focus();
  }, []);

  const answeredCount = useMemo(
    () =>
      (schema?.chip_groups || []).filter((g) => {
        const v = selected[g.id];
        return Array.isArray(v) ? v.length > 0 : !!v;
      }).length,
    [schema, selected]
  );

  function resetAll() {
    localStorage.removeItem('razbor.sessionId');
    setStage('input');
    setSessionId(null);
    setExtraction(null);
    setSchema(null);
    setPayload(null);
    setSelected({});
    setAnswers({});
    setError('');
    setShowJson(false);
    setCopied(false);
    // query не очищаем — пользователю может быть удобно повторить
    setTimeout(() => textareaRef.current?.focus(), 50);
  }

  async function handleStart() {
    const q = query.trim();
    if (!q) {
      setError('Запрос пустой. Напиши хотя бы одну честную фразу.');
      return;
    }
    setBusy(true);
    setError('');
    try {
      const data = await startSession(q);
      setSessionId(data.session_id);
      setExtraction(data.initial_extraction);
      setSchema(data.calibration_schema);
      setSelected({});
      setAnswers({});
      localStorage.setItem('razbor.sessionId', data.session_id);
      setStage('calibration');
    } catch (e) {
      setError(`Не удалось начать сессию: ${e.message}`);
    } finally {
      setBusy(false);
    }
  }

  function toggleChip(group, optionId) {
    setSelected((prev) => {
      const next = { ...prev };
      if (group.multi) {
        const cur = Array.isArray(prev[group.id]) ? prev[group.id] : [];
        next[group.id] = cur.includes(optionId) ? cur.filter((x) => x !== optionId) : [...cur, optionId];
        if (next[group.id].length === 0) delete next[group.id];
      } else {
        next[group.id] = prev[group.id] === optionId ? undefined : optionId;
        if (next[group.id] === undefined) delete next[group.id];
      }
      return next;
    });
  }

  async function handleCalibrate(skipped) {
    if (!sessionId) return;
    setBusy(true);
    setError('');
    try {
      const cleanAnswers = Object.fromEntries(
        Object.entries(answers).filter(([, v]) => v && v.trim())
      );
      const result = await calibrateSession(sessionId, {
        selected_chips: skipped ? {} : selected,
        optional_answers: skipped ? {} : cleanAnswers,
        skipped,
      });
      setPayload(result);
      setStage('inspector');
    } catch (e) {
      setError(`Не удалось упаковать контекст: ${e.message}`);
    } finally {
      setBusy(false);
    }
  }

  function onQueryKeyDown(e) {
    if ((e.ctrlKey || e.metaKey) && e.key === 'Enter') {
      e.preventDefault();
      if (!busy) handleStart();
    }
  }

  async function copyJson() {
    try {
      await navigator.clipboard.writeText(JSON.stringify(payload, null, 2));
      setCopied(true);
      setTimeout(() => setCopied(false), 1800);
    } catch {
      /* clipboard недоступен — JSON всё равно виден на экране */
    }
  }

  const payloadGroupsById = useMemo(() => {
    const map = {};
    (schema?.chip_groups || []).forEach((g) => (map[g.id] = g));
    return map;
  }, [schema]);

  return (
    <div className="shell">
      <header className="topbar">
        <div className="brand">
          <span className="brand-mark">▚</span> RAZBOR
          <span className="brand-sub">context terminal / agent 01</span>
        </div>
        <div className="topbar-right">
          {mockMode !== null && (
            <span className={`mode-badge ${mockMode ? 'mode-mock' : 'mode-real'}`}>
              LLM: {mockMode ? 'MOCK' : 'REAL'}
            </span>
          )}
          <nav className="steps">
            <span className={stage === 'input' ? 'step active' : 'step'}>01 ввод</span>
            <span className="step-sep">—</span>
            <span className={stage === 'calibration' ? 'step active' : 'step'}>02 калибровка</span>
            <span className="step-sep">—</span>
            <span className={stage === 'inspector' ? 'step active' : 'step'}>03 контекст</span>
          </nav>
        </div>
      </header>

      {error && (
        <div className="error-bar" role="alert">
          ⚠ {error}
        </div>
      )}

      {stage === 'input' && (
        <main className="screen">
          <p className="eyebrow">// короткий запрос, без предысторий</p>
          <h1 className="title">Что застряло?</h1>
          <p className="hint">
            1–3 предложения. Агент 1 вскроет сказанное и недосказанное, сверит с профилем
            и задаст только те вопросы, на которые профиля не хватает.
          </p>

          <textarea
            ref={textareaRef}
            className="query-input"
            placeholder="Например: меня заставляют брать сверхурочные, я должен терпеть, потому что боюсь потерять работу…"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            onKeyDown={onQueryKeyDown}
            rows={4}
            maxLength={4000}
            disabled={busy}
          />
          <div className="input-row">
            <span className="char-count">{query.length} / 4000 · Ctrl/⌘ + Enter — отправить</span>
            <button
              className="btn-ghost"
              onClick={() => setQuery(EXAMPLE_QUERY)}
              disabled={busy}
              type="button"
            >
              подставить пример
            </button>
          </div>

          <button className="btn-primary" onClick={handleStart} disabled={busy || !query.trim()}>
            {busy ? 'Агент анализирует…' : 'Запустить разбор →'}
          </button>
        </main>
      )}

      {stage === 'calibration' && schema && (
        <main className="screen">
          <p className="eyebrow">// блиц-калибровка · {answeredCount} из {schema.chip_groups.length} групп закрыто</p>
          <h1 className="title">Закрой белые пятна</h1>

          {extraction && (
            <div className="extraction-strip">
              <span className="tag">домен: {extraction.domain}</span>
              <span className="tag">тупик: {extraction.problem_type}</span>
              <span className={`tag ${urgencyClass(extraction.urgency_level)}`}>
                срочность: {extraction.urgency_level}
              </span>
            </div>
          )}

          {extraction?.context_gaps?.length > 0 && (
            <section className="card card-gaps">
              <h2 className="card-title">Что неизвестно и важно</h2>
              <ul className="bullet-list">
                {extraction.context_gaps.map((g, i) => (
                  <li key={i}>{g}</li>
                ))}
              </ul>
            </section>
          )}

          {extraction?.linguistic_markers?.length > 0 && (
            <section className="card">
              <h2 className="card-title">Уже видно между строк</h2>
              <ul className="bullet-list markers">
                {extraction.linguistic_markers.map((m, i) => (
                  <li key={i}>
                    <code>«{m.quote}»</code> — {m.interpretation}
                  </li>
                ))}
              </ul>
            </section>
          )}

          <div className="chip-groups">
            {schema.chip_groups.map((group) => (
              <section className="card" key={group.id}>
                <h2 className="card-title">
                  {group.label}
                  <span className="multi-hint">{group.multi ? ' · мультивыбор' : ''}</span>
                </h2>
                <div className="chips">
                  {group.options.map((opt) => {
                    const val = selected[group.id];
                    const active = group.multi
                      ? Array.isArray(val) && val.includes(opt.id)
                      : val === opt.id;
                    return (
                      <button
                        key={opt.id}
                        type="button"
                        className={`chip ${active ? 'chip-active' : ''}`}
                        onClick={() => toggleChip(group, opt.id)}
                        disabled={busy}
                      >
                        {opt.label}
                      </button>
                    );
                  })}
                </div>
              </section>
            ))}
          </div>

          {schema.optional_questions?.length > 0 && (
            <div className="optional-questions">
              {schema.optional_questions.map((q) => (
                <section className="card" key={q.id}>
                  <h2 className="card-title card-title-question">{q.question}</h2>
                  <p className="optional-tag">необязательно</p>
                  <input
                    className="text-input"
                    type="text"
                    placeholder="Пара слов — своими словами."
                    value={answers[q.id] || ''}
                    onChange={(e) => setAnswers((a) => ({ ...a, [q.id]: e.target.value }))}
                    disabled={busy}
                  />
                </section>
              ))}
            </div>
          )}

          <div className="actions-row">
            <button className="btn-primary" onClick={() => handleCalibrate(false)} disabled={busy}>
              {busy ? 'Упаковываю…' : 'Передать контекст →'}
            </button>
            <button className="btn-danger-ghost" onClick={() => handleCalibrate(true)} disabled={busy}>
              Пропустить калибровку
            </button>
          </div>
          <p className="skip-note">
            Пропуск фиксируется в payload честно пометкой — следующий этап пойдёт вслепую.
          </p>
        </main>
      )}

      {stage === 'inspector' && payload && (
        <main className="screen">
          <p className="eyebrow">// session {payload.session_id} · {payload.created_at}</p>
          <h1 className="title">Контекст упакован</h1>

          {payload.calibration?.skipped && (
            <div className="warn-bar">⚠ Калибровка пропущена — белые пятна остались незакрытыми.</div>
          )}

          <section className="card card-summary">
            <h2 className="card-title">Вердикт Агента 1</h2>
            <p className="summary-text">{payload.agent_summary}</p>
            <div className="extraction-strip">
              <span className="tag">домен: {payload.domain}</span>
              <span className="tag">тупик: {payload.problem_type}</span>
              <span className={`tag ${urgencyClass(payload.urgency_level)}`}>
                срочность: {payload.urgency_level}
              </span>
              <span className="tag">ready_for_next_stage: {String(payload.ready_for_next_stage)}</span>
            </div>
          </section>

          <section className="card">
            <h2 className="card-title">Сырой запрос</h2>
            <p className="raw-query">«{payload.raw_query}»</p>
          </section>

          {payload.explicit_facts?.length > 0 && (
            <section className="card">
              <h2 className="card-title">Явно заявлено</h2>
              <ul className="bullet-list">
                {payload.explicit_facts.map((f, i) => (
                  <li key={i}>{f}</li>
                ))}
              </ul>
            </section>
          )}

          {payload.linguistic_analysis?.length > 0 && (
            <section className="card">
              <h2 className="card-title">Микро-лингвистика</h2>
              <ul className="bullet-list markers">
                {payload.linguistic_analysis.map((m, i) => (
                  <li key={i}>
                    <span className="marker-type">{m.marker}</span>
                    <code>«{m.quote}»</code> — {m.interpretation}
                  </li>
                ))}
              </ul>
            </section>
          )}

          {payload.context_gaps?.length > 0 && (
            <section className="card">
              <h2 className="card-title">Белые пятна реальности</h2>
              <ul className="bullet-list">
                {payload.context_gaps.map((g, i) => (
                  <li key={i}>{g}</li>
                ))}
              </ul>
            </section>
          )}

          <section className="card">
            <h2 className="card-title">Профиль: подтянуто автоматически</h2>
            {payload.profile_insights?.pulled_facts?.length > 0 ? (
              <ul className="bullet-list">
                {payload.profile_insights.pulled_facts.map((f, i) => (
                  <li key={i}>{f}</li>
                ))}
              </ul>
            ) : (
              <p className="empty-note">Ничего релевантного из профиля не подтянулось.</p>
            )}

            {payload.profile_insights?.contradictions?.length > 0 && (
              <>
                <h3 className="sub-title">Противоречия с профилем</h3>
                <ul className="bullet-list">
                  {payload.profile_insights.contradictions.map((c, i) => (
                    <li key={i}>
                      <strong>Заявлено:</strong> {c.profile_fact}
                      <br />
                      <strong>Паттерн:</strong> {c.observed}
                      <br />
                      <em>{c.note}</em>
                    </li>
                  ))}
                </ul>
              </>
            )}

            {payload.profile_insights?.blind_spots?.length > 0 && (
              <>
                <h3 className="sub-title">Слепые зоны (подозрения профиля)</h3>
                <ul className="bullet-list">
                  {payload.profile_insights.blind_spots.map((b, i) => (
                    <li key={i}>{b}</li>
                  ))}
                </ul>
              </>
            )}
          </section>

          <section className="card">
            <h2 className="card-title">Калибровка</h2>
            {payload.calibration?.skipped ? (
              <p className="empty-note">Пропущена пользователем.</p>
            ) : (
              <>
                {Object.keys(payload.calibration?.chips || {}).length > 0 ? (
                  <dl className="kv-list">
                    {Object.entries(payload.calibration.chips).map(([gid, val]) => (
                      <div className="kv-row" key={gid}>
                        <dt>{payloadGroupsById[gid]?.label || gid}</dt>
                        <dd>
                          {Array.isArray(val)
                            ? val.map((v) => <ChipLabel key={v} group={payloadGroupsById[gid]} optionId={v} />).reduce((acc, el, i) => (i === 0 ? [el] : [...acc, ', ', el]), [])
                            : val !== undefined && val !== null && (
                                <ChipLabel group={payloadGroupsById[gid]} optionId={val} />
                              )}
                        </dd>
                      </div>
                    ))}
                  </dl>
                ) : (
                  <p className="empty-note">Чипсы не выбраны.</p>
                )}
                {Object.keys(payload.calibration?.optional_answers || {}).length > 0 && (
                  <>
                    <h3 className="sub-title">Открытые ответы</h3>
                    <dl className="kv-list">
                      {Object.entries(payload.calibration.optional_answers).map(([qid, val]) => (
                        <div className="kv-row" key={qid}>
                          <dt>{qid}</dt>
                          <dd>{val}</dd>
                        </div>
                      ))}
                    </dl>
                  </>
                )}
              </>
            )}
          </section>

          <section className="card">
            <div className="json-head">
              <h2 className="card-title">SessionContextPayload (JSON)</h2>
              <div className="json-buttons">
                <button className="btn-ghost" onClick={() => setShowJson((v) => !v)} type="button">
                  {showJson ? 'скрыть' : 'показать raw'}
                </button>
                <button className="btn-ghost" onClick={copyJson} type="button">
                  {copied ? 'скопировано ✓' : 'копировать JSON'}
                </button>
              </div>
            </div>
            {showJson && <pre className="json-view">{JSON.stringify(payload, null, 2)}</pre>}
          </section>

          <div className="actions-row">
            <button className="btn-primary" onClick={resetAll}>
              Новая проверка
            </button>
          </div>
        </main>
      )}

      <footer className="footer">
        razbor · итерация 1 — только сборка контекста. Выводы и стратегии — позже.
      </footer>
    </div>
  );
}

// STAGE_LABEL не используется в разметке (подписи инлайн), оставлен для совместимости.
void STAGE_LABEL;
