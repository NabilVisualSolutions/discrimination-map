import { useRef, useState, type ReactNode } from "react"
import { useTranslation } from "react-i18next"
import { binAxis, niceMax, type Bin } from "../../lib/incidents"

// Every chart shows one series (a count of incidents), so all use one colour
// and need no legend. Values are reachable by mouse, touch and keyboard, and
// each chart has the same numbers as a table.

interface Tip { x: number; y: number; head: string; value: string }

function useTip() {
  const box = useRef<HTMLDivElement>(null)
  const [tip, setTip] = useState<Tip | null>(null)
  const show = (el: Element, head: string, value: string) => {
    const b = box.current!.getBoundingClientRect()
    const r = el.getBoundingClientRect()
    // Kept inside the card, so it is never cut off at a screen edge.
    const x = Math.min(Math.max(r.left + r.width / 2 - b.left, 80), b.width - 80)
    setTip({ x, y: r.top - b.top, head, value })
  }
  const on = (head: string, value: string) => ({
    onMouseEnter: (e: React.MouseEvent) => show(e.currentTarget, head, value),
    onMouseLeave: () => setTip(null),
    onFocus: (e: React.FocusEvent) => show(e.currentTarget, head, value),
    onBlur: () => setTip(null),
    onClick: (e: React.MouseEvent) => show(e.currentTarget, head, value),
  })
  const node = tip && (
    <div className="ch-tip" style={{ left: tip.x, top: tip.y }} role="presentation">
      <b>{tip.value}</b>
      <span>{tip.head}</span>
    </div>
  )
  return { box, on, node }
}

export function ChartCard({ title, sub, head, rows, children, wide }: {
  title: string
  sub?: ReactNode
  /** column names and rows of the table view */
  head: string[]
  rows: (string | number)[][]
  children: ReactNode
  wide?: boolean
}) {
  const { t } = useTranslation()
  return (
    <section className={`ch-card${wide ? " wide" : ""}`}>
      <h2>{title}</h2>
      {sub && <p className="ch-sub">{sub}</p>}
      {rows.length === 0 ? <p className="muted">{t("c.none")}</p> : children}
      {rows.length > 0 && (
        <details>
          <summary>{t("c.asTable")}</summary>
          <div className="ch-tablewrap">
            <table>
              <thead><tr>{head.map((h) => <th key={h} scope="col">{h}</th>)}</tr></thead>
              <tbody>
                {rows.map((r, i) => (
                  <tr key={i}>{r.map((c, j) => (j === 0 ? <th key={j} scope="row">{c}</th> : <td key={j}>{c}</td>))}</tr>
                ))}
              </tbody>
            </table>
          </div>
        </details>
      )}
    </section>
  )
}

/** Horizontal bars with the value at the end of each. */
export function Bars({ rows }: { rows: { key: string; label: string; n: number }[] }) {
  const { i18n } = useTranslation()
  const max = Math.max(1, ...rows.map((r) => r.n))
  const total = rows.reduce((s, r) => s + r.n, 0)
  const { box, on, node } = useTip()
  return (
    <div className="ch-bars" ref={box} role="list">
      {rows.map((r) => (
        <div key={r.key} role="listitem" className="ch-bar" tabIndex={0} aria-label={`${r.label}: ${r.n}`}
          {...on(r.label, `${r.n.toLocaleString(i18n.language)} (${(r.n / total).toLocaleString(i18n.language, { style: "percent", maximumFractionDigits: 1 })})`)}>
          <span className="ch-l">{r.label}</span>
          <span className="ch-track"><i style={{ width: `${(r.n / max) * 100}%` }} /></span>
          <span className="ch-v">{r.n.toLocaleString(i18n.language)}</span>
        </div>
      ))}
      {node}
    </div>
  )
}

export function binLabel(start: string, bin: Bin, lang: string, short = false): string {
  const d = new Date(start + "T12:00:00Z")
  const o: Intl.DateTimeFormatOptions =
    bin === "month" ? { month: "short", year: "numeric" } : short ? { day: "numeric", month: "short" } : { day: "numeric", month: "short", year: "numeric" }
  return d.toLocaleDateString(lang, { ...o, timeZone: "UTC" })
}

/** So few axis labels that they never touch, also on a phone. */
const labelEvery = (n: number) => Math.max(1, Math.ceil(n / (matchMedia("(max-width: 760px)").matches ? 3 : 6)))

/** Columns over time. Time runs left to right in every language, as on the axis. */
export function Columns({ values, days, bin }: { values: Record<string, number>; days: string[]; bin: Bin }) {
  const { i18n } = useTranslation()
  const axis = binAxis(days, bin)
  const top = niceMax(Math.max(...axis.map((b) => values[b] ?? 0)))
  const { box, on, node } = useTip()
  const every = labelEvery(axis.length)
  return (
    <div className="ch-cols" ref={box} dir="ltr">
      <div className="ch-y" aria-hidden>
        {[top, top / 2, 0].map((v) => <span key={v}>{v.toLocaleString(i18n.language)}</span>)}
      </div>
      <div className="ch-plot" role="list">
        {axis.map((b) => {
          const n = values[b] ?? 0
          const label = binLabel(b, bin, i18n.language)
          return (
            <div key={b} role="listitem" className="ch-col" tabIndex={n ? 0 : -1} aria-label={`${label}: ${n}`} {...on(label, n.toLocaleString(i18n.language))}>
              <i style={{ height: `${(n / top) * 100}%` }} />
            </div>
          )
        })}
      </div>
      <div className="ch-x" aria-hidden>
        {axis.map((b, i) => <span key={b}>{i % every === 0 ? <em>{binLabel(b, bin, i18n.language, true)}</em> : null}</span>)}
      </div>
      {node}
    </div>
  )
}

// One hue, dark to bright on the dark surface: near-zero recedes.
const RAMP = ["#0f2a4a", "#154074", "#1b579f", "#2672c4", "#4f9bea", "#9cc8f8"]
/** Square root, so one very large cell does not flatten all others. */
const step = (n: number, max: number) => RAMP[Math.min(RAMP.length - 1, Math.floor(Math.sqrt(n / max) * RAMP.length))]

export function Heat({ rows, days, bin }: { rows: { key: string; label: string; values: Record<string, number> }[]; days: string[]; bin: Bin }) {
  const { i18n } = useTranslation()
  const axis = binAxis(days, bin)
  const max = Math.max(1, ...rows.flatMap((r) => Object.values(r.values)))
  const { box, on, node } = useTip()
  const every = labelEvery(axis.length)
  return (
    <div className="ch-heat" ref={box}>
      {rows.map((r) => (
        <div key={r.key} className="ch-hrow">
          <span className="ch-l">{r.label}</span>
          <div className="ch-cells" dir="ltr" role="list" aria-label={r.label}>
            {axis.map((b) => {
              const n = r.values[b] ?? 0
              const label = `${r.label}, ${binLabel(b, bin, i18n.language)}`
              return <i key={b} role="listitem" tabIndex={n ? 0 : -1} aria-label={`${label}: ${n}`} style={n ? { background: step(n, max) } : undefined} {...on(label, n.toLocaleString(i18n.language))} />
            })}
          </div>
        </div>
      ))}
      <div className="ch-hrow" aria-hidden>
        <span className="ch-l" />
        <div className="ch-x" dir="ltr">
          {axis.map((b, i) => <span key={b}>{i % every === 0 ? <em>{binLabel(b, bin, i18n.language, true)}</em> : null}</span>)}
        </div>
      </div>
      <div className="ch-key" dir="ltr" aria-hidden>
        <span>1</span>{RAMP.map((c) => <i key={c} style={{ background: c }} />)}<span>{max.toLocaleString(i18n.language)}</span>
      </div>
      {node}
    </div>
  )
}
