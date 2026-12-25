import { useMemo, useState } from "react"
import { useTranslation } from "react-i18next"
import type { Report } from "../../lib/api"
import type { MapEntry } from "../../lib/incidents"
import { isHuman } from "../../lib/review"
import { kindOf } from "../../lib/kinds"
import { certaintyOf, whenText } from "../../lib/certainty"
import { Mark } from "../../lib/Mark"

export function IncidentTable({
  rows,
  onOpen,
}: {
  rows: MapEntry[]
  onOpen: (r: MapEntry) => void
}) {
  const { t, i18n } = useTranslation()
  const [sort, setSort] = useState<{ key: keyof Report | "when"; dir: 1 | -1 }>({ key: "when", dir: -1 })
  const sorted = useMemo(() => {
    const val = (r: Report) =>
      sort.key === "when" ? (r.occurred_at ?? r.created_at) : ((r[sort.key] as string | number | null) ?? "")
    return [...rows].sort((a, b) => (val(a) > val(b) ? sort.dir : val(a) < val(b) ? -sort.dir : 0))
  }, [rows, sort])

  const th = (key: keyof Report | "when", label: string) => (
    <th onClick={() => setSort((s) => ({ key, dir: s.key === key && s.dir === 1 ? -1 : 1 }))}>
      {label}
      {sort.key === key ? (sort.dir === 1 ? " ▲" : " ▼") : ""}
    </th>
  )

  const exportCsv = () => {
    const head = ["id", "date", "category", "review", "human_verified", "place", "links", "nvs_report", "title", "url"]
    // A leading = + - @ would run as a formula in a spreadsheet program.
    const esc = (v: unknown) => `"${String(v ?? "").replace(/^[=+\-@\t\r]/, "'$&").replace(/"/g, '""')}"`
    const lines = [
      head.join(","),
      ...sorted.map((r) =>
        [
          r.id,
          new Date((r.occurred_at ?? r.created_at) * 1000).toISOString().slice(0, 10),
          r.category,
          r.incident.review,
          isHuman(r) ? "yes" : "no",
          r.place ?? "",
          r.incident.n_leads + r.incident.n_sources,
          r.incident.has_report ? "yes" : "no",
          r.title,
          `${location.origin}/incidents/${r.id}`,
        ]
          .map(esc)
          .join(",")
      ),
    ]
    const blob = new Blob([lines.join("\n")], { type: "text/csv" })
    const a = document.createElement("a")
    a.href = URL.createObjectURL(blob)
    a.download = `incidents-${new Date().toISOString().slice(0, 10)}.csv`
    a.click()
    URL.revokeObjectURL(a.href)
  }

  return (
    <div className="tablewrap">
      <div className="table-bar">
        <span className="muted sm">{t("table.count", { n: sorted.length })}</span>
        <button className="btn sm" onClick={exportCsv}>{t("table.csv")}</button>
      </div>
      <div className="table-scroll">
        <table className="sheet-table">
          <thead>
            <tr>
              {th("id", "#")}
              {th("when", t("table.date"))}
              {th("category", t("table.category"))}
              {th("status", t("table.status"))}
              {th("place", t("table.place"))}
              {th("title", t("table.title"))}
            </tr>
          </thead>
          <tbody>
            {sorted.slice(0, 1000).map((r) => (
              <tr key={r.id} onClick={() => onOpen(r)}>
                <td>{r.id}</td>
                <td>{whenText(r, i18n.language, t)}</td>
                <td>
                  <span className="td-kind"><Mark kind={kindOf(r.category)} certainty={certaintyOf(r)} size={18} />{t(`kind.${kindOf(r.category)}`)}</span>
                </td>
                <td>{t(`cert.${certaintyOf(r)}`)}</td>
                <td>{r.place || "—"}</td>
                <td className="td-title"><button type="button" className="linklike">{r.title}</button></td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  )
}
