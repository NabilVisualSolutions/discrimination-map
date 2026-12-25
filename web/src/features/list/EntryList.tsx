import { useEffect, useState } from "react"
import { useTranslation } from "react-i18next"
import type { MapEntry } from "../../lib/incidents"
import type { CategoryMeta } from "../../lib/api"
import { kindOf } from "../../lib/kinds"
import { certaintyOf, whenText } from "../../lib/certainty"
import { Mark } from "../../lib/Mark"

const PAGE = 60

export function EntryList({ rows, categories, onOpen }: { rows: MapEntry[]; categories: Record<string, CategoryMeta>; onOpen: (r: MapEntry) => void }) {
  const { t, i18n } = useTranslation()
  const [shown, setShown] = useState(PAGE)
  // A new search starts short again.
  useEffect(() => setShown(PAGE), [rows.length])
  return (
    <ul className="entries">
      {rows.slice(0, shown).map((r) => {
        const kind = kindOf(r.category)
        const certainty = certaintyOf(r)
        const aimed = categories[r.category.split(/[,|/]/)[0]?.trim().toLowerCase()]?.label
        return (
          <li key={r.id}>
            <button type="button" className="entry" onClick={() => onOpen(r)}>
              <Mark kind={kind} certainty={certainty} size={32} />
              <span className="entry-main">
                <span className="entry-t" dir="auto">{r.title}</span>
                <span className="entry-m">
                  <b>{kind === "other" && aimed ? aimed : t(`kind.${kind}`)}</b>
                  <span>{t(`cert.${certainty}`)}</span>
                  <span>{r.place || "—"}</span>
                  <span>{whenText(r, i18n.language, t)}</span>
                  <span>{t("l.links", { n: r.incident.n_leads + r.incident.n_sources })}</span>
                  {r.incident.has_report && <span>{t("inc.nvs")}</span>}
                  {r.fuzzed && <span>{t("detail.approx")}</span>}
                </span>
              </span>
            </button>
          </li>
        )
      })}
      {rows.length > shown && (
        <li><button type="button" className="btn wide" onClick={() => setShown((n) => n + PAGE)}>{t("list.more")}</button></li>
      )}
    </ul>
  )
}
