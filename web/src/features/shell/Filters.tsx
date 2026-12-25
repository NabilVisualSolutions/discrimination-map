import { useTranslation } from "react-i18next"
import { KINDS, type Kind } from "../../lib/kinds"
import { Mark } from "../../lib/Mark"
import type { CategoryMeta } from "../../lib/api"

/** Categories that say who an incident was aimed at, not what happened. */
export const AIMED_AT = ["racism", "antisemitism", "islamophobia", "xenophobia", "homophobia_transphobia"]

export type Period = "all" | "d7" | "d30" | "y1"
export const PERIOD_DAYS: Record<Period, number | null> = { all: null, d7: 7, d30: 30, y1: 365 }

export type Filter = {
  kinds: Set<Kind>   // hidden kinds
  aimed: Set<string> // empty = everyone
  checkedOnly: boolean
}
export const NO_FILTER: Filter = { kinds: new Set(), aimed: new Set(), checkedOnly: false }
export const filterCount = (f: Filter) => f.kinds.size + f.aimed.size + (f.checkedOnly ? 1 : 0)

const flip = <T,>(s: Set<T>, v: T) => {
  const n = new Set(s)
  if (!n.delete(v)) n.add(v)
  return n
}

export function PeriodChips({ period, onChange }: { period: Period; onChange: (p: Period) => void }) {
  const { t } = useTranslation()
  return (
    <div className="chips" role="group" aria-label={t("period.label")}>
      {(Object.keys(PERIOD_DAYS) as Period[]).map((p) => (
        <button key={p} type="button" className="chip" aria-pressed={period === p} onClick={() => onChange(p)}>
          {t(`period.${p}`)}
        </button>
      ))}
    </div>
  )
}

export function FilterPanel({
  filter,
  onChange,
  categories,
  context,
  onContext,
}: {
  filter: Filter
  onChange: (f: Filter) => void
  categories: Record<string, CategoryMeta>
  context: boolean
  onContext: (v: boolean) => void
}) {
  const { t } = useTranslation()
  return (
    <div className="filters">
      <fieldset>
        <legend>{t("filter.kinds")}</legend>
        {KINDS.map((k) => (
          <label key={k} className="check">
            <input type="checkbox" checked={!filter.kinds.has(k)} onChange={() => onChange({ ...filter, kinds: flip(filter.kinds, k) })} />
            <Mark kind={k} size={24} />
            <span>{t(`kind.${k}`)}</span>
          </label>
        ))}
      </fieldset>
      <fieldset>
        <legend>{t("filter.aimed")}</legend>
        <p className="muted sm">{t("filter.aimedHint")}</p>
        <div className="chips">
          {AIMED_AT.filter((c) => categories[c]).map((c) => (
            <button key={c} type="button" className="chip" aria-pressed={filter.aimed.has(c)} onClick={() => onChange({ ...filter, aimed: flip(filter.aimed, c) })}>
              {categories[c].label}
            </button>
          ))}
        </div>
      </fieldset>
      <label className="check">
        <input type="checkbox" checked={filter.checkedOnly} onChange={() => onChange({ ...filter, checkedOnly: !filter.checkedOnly })} />
        <span>{t("filter.checkedOnly")}</span>
      </label>
      <label className="check">
        <input type="checkbox" checked={context} onChange={(e) => onContext(e.target.checked)} />
        <span>{t("map.context")}</span>
      </label>
      {filterCount(filter) > 0 && (
        <button type="button" className="btn" onClick={() => onChange(NO_FILTER)}>{t("filter.clear")}</button>
      )}
    </div>
  )
}
