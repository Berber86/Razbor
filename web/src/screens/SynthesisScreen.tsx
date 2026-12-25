interface Props {
  count: number
  perSlice: number
}

const LINES = [
  'передача контекста агенту 2 — swarm_generator',
  'разложение на 4 среза реальности',
  'отсев банальностей и пересказа запроса',
  'привязка к противоречиям и белым пятнам',
  'нормировка стартовых весов к 1.0',
  'вызов агента 3 — info_gain_selector',
]

/** Экран ожидания синтеза роя: пока Агент 2 собирает N версий, показываем ход. */
export function SynthesisScreen({ count, perSlice }: Props) {
  return (
    <section className="screen screen--loading" aria-busy>
      <div className="screen__head">
        <span className="kicker">03 — синтез роя</span>
        <h1 className="screen__title">Синтез {count} гипотез…</h1>
        <p className="screen__lede">
          {perSlice} версии на каждый из четырёх срезов. Каждая гипотеза — проверяемое утверждение, а не пересказ
          запроса.
        </p>
      </div>

      <ul className="trace" aria-label="ход синтеза">
        {LINES.map((line, index) => (
          <li key={line} className="trace__line" style={{ animationDelay: `${index * 120}ms` }}>
            <span className="trace__marker">›</span>
            {line}
            <span className="trace__dots" />
            <span className="trace__state">{index === LINES.length - 1 ? '…' : 'ok'}</span>
          </li>
        ))}
      </ul>

      <div className="progress">
        <div className="progress__bar" />
      </div>
    </section>
  )
}
