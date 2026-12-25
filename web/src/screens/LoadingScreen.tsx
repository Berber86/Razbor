interface Props {
  query: string
}

const LINES = [
  'чтение профиля пользователя (read-only)',
  'вызов агента 1 — context_gap_analyzer',
  'микро-лингвистический разбор запроса',
  'сверка с life_nuances · поиск расхождений',
  'расчёт белых пятен реальности',
  'сборка пакета калибровки',
]

export function LoadingScreen({ query }: Props) {
  return (
    <section className="screen screen--loading" aria-busy>
      <div className="screen__head">
        <span className="kicker">01 — вход · обработка</span>
        <h1 className="screen__title">Разбираю формулировку.</h1>
      </div>

      <blockquote className="query-echo">{query}</blockquote>

      <ul className="trace" aria-label="ход обработки">
        {LINES.map((line, index) => (
          <li key={line} className="trace__line" style={{ animationDelay: `${index * 110}ms` }}>
            <span className="trace__marker">›</span>
            {line}
            <span className="trace__dots" />
            <span className="trace__state">ok</span>
          </li>
        ))}
      </ul>

      <div className="progress">
        <div className="progress__bar" />
      </div>
    </section>
  )
}
