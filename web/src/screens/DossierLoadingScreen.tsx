const LINES = [
  'передача контекста и роя агенту 4 — tough_strategist',
  'сверка победивших гипотез с историей зондов',
  'противоречия и защиты профиля → анатомия самообмана',
  'проверка среза скрытой выгоды (отсечён или нет)',
  'сборка 5 блоков: вердикт → реальность → ловушка → выгода → рычаг',
]

interface Props {
  hypothesisCount?: number
}

/** Лоадер синтеза досье: переход в Шаг 3 сразу после остановки воронки. */
export function DossierLoadingScreen({ hypothesisCount }: Props) {
  return (
    <section className="screen screen--loading" aria-busy>
      <div className="screen__head">
        <span className="kicker">06 — сборка досье</span>
        <h1 className="screen__title">Синтез стратегического досье…</h1>
        <p className="screen__lede">
          {hypothesisCount
            ? `${hypothesisCount} гипотез сжаты до пяти блоков: вердикт, конфликт реальности, самообман, скрытый контекст, рычаг.`
            : 'Пять блоков: вердикт, конфликт реальности, самообман, скрытый контекст, рычаг.'}
        </p>
      </div>

      <ul className="trace" aria-label="ход сборки досье">
        {LINES.map((line, index) => (
          <li key={line} className="trace__line" style={{ animationDelay: `${index * 130}ms` }}>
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
