import { useTranslation } from "react-i18next"
import type { Law } from "../../lib/api"
import { AWARENESS } from "../../lib/awareness"

/** The law and the symbols: what an entry may break, and what to recognise. */
export function Learn({ laws, lawFilter, onLaw, onSpot }: { laws: Law[]; lawFilter: string | null; onLaw: (code: string) => void; onSpot: () => void }) {
  const { t, i18n } = useTranslation()
  const aw = (AWARENESS as Record<string, typeof AWARENESS.en>)[i18n.language] || AWARENESS.en
  return (
    <div className="page">
      <h2>{t("nav.learn")}</h2>
      <a className="link-row" href="/guide" target="_blank" rel="noreferrer">{t("involved.guide")}</a>
      <a className="link-row" href="/awareness" target="_blank" rel="noreferrer">{t("involved.awareness")}</a>

      <h3>{t("tab.laws")}</h3>
      <p className="muted">{t("laws.intro")}</p>
      {laws.length === 0 && <p className="muted">{t("loadingShort")}</p>}
      {laws.map((l) => (
        <button key={l.code} type="button" className={`card card-btn${lawFilter === l.code ? " on" : ""}`} onClick={() => onLaw(l.code)}>
          <div className="card-k">
            {l.code}
            <span className="law-count">{t("laws.count", { n: l.count })}</span>
          </div>
          <div className="card-t">{l.title}</div>
          {l.summary && <p className="muted sm">{l.summary}</p>}
          {l.penalty && <p className="muted sm"><b>{t("detail.penalty")}:</b> {l.penalty}</p>}
        </button>
      ))}

      <h3>{t("tab.symbols")}</h3>
      <button type="button" className="btn primary wide" onClick={onSpot}>{t("symbols.spot")}</button>
      <h4>{aw.h1}</h4>
      <p className="muted">{aw.lede}</p>
      {aw.symbols.map((s: { code: string; title: string; body: string }) => (
        <div key={s.title} className="card">
          <div className="card-k">{s.code}</div>
          <div className="card-t">{s.title}</div>
          <p className="muted sm">{s.body}</p>
        </div>
      ))}
    </div>
  )
}
