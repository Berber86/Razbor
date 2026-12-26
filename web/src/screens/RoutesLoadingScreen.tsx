/** Промежуточный экран сборки маршрутов: не притворяемся, что ответ уже есть. */
export function RoutesLoadingScreen() {
  return (
    <section className="screen screen--routes routes-loading">
      <div className="screen__head">
        <span className="kicker">05 — маршруты</span>
        <h1 className="screen__title">Проектирую пространство решений.</h1>
        <p className="screen__lede">
          Strategy_Architect собирает 2–3 ставки с разной архитектурой: инфраструктура, локальная
          оптимизация и форсированный сдвиг. Цена и хвостовой риск не будут спрятаны.
        </p>
      </div>
      <div className="routes-grid routes-grid--loading" aria-hidden>
        {[1, 2, 3].map((index) => (
          <div key={index} className="route-skeleton">
            <span className="route-skeleton__id">R{index}</span>
            <span className="route-skeleton__line route-skeleton__line--wide" />
            <span className="route-skeleton__line" />
            <span className="route-skeleton__line route-skeleton__line--short" />
            <span className="route-skeleton__line" />
            <span className="route-skeleton__line route-skeleton__line--short" />
          </div>
        ))}
      </div>
      <p className="routes-loading__status">
        <span className="dot dot--live" /> сначала факты и ограничения, потом маршруты
      </p>
    </section>
  )
}
