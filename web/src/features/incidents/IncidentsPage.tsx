import { useEffect, useMemo, useState } from "react"
import { useQuery } from "@tanstack/react-query"
import { useTranslation } from "react-i18next"
import { ConsentBanner } from "../../ConsentBanner"
import { LOCALES, applyLocale, type Locale } from "../../i18n"
import { api, type CategoryMeta } from "../../lib/api"
import { useCategories } from "../../lib/categories"
import { catKey } from "../../lib/category-icons"
import { NO_FILTERS, binFor, binStart, fromParams, sumBins, toParams, type Filters, type Incident, type Stats } from "../../lib/incidents"
import { CatIcon, ReviewBadge, lift } from "../../lib/ui"
import { Bars, ChartCard, Columns, Heat, binLabel } from "./charts"
import { DATE_LABEL, IncidentFile, showDate, sourceName } from "./IncidentFile"

// /incidents: every incident, for researchers and visitors. "Data and charts"
// reads counts the server worked out; "Incidents and NVS reports" is a paged
// list. Neither ever downloads the whole collection.

type Tab = "data" | "list"
type Where = { tab: Tab; id: number | null; f: Filters; page: number; sort: "date" | "coverage" }

function read(): Where {
  const p = new URLSearchParams(location.search)
  const id = /^\/incidents\/(\d+)/.exec(location.pathname)
  return {
    tab: p.get("tab") === "list" ? "list" : "data",
    id: id ? Number(id[1]) : null,
    f: fromParams(p),
    page: Math.max(1, Math.floor(Number(p.get("page"))) || 1),
    sort: p.get("sort") === "coverage" ? "coverage" : "date",
  }
}
function address(w: Where): string {
  const p = toParams(w.f)
  if (w.tab === "list") p.set("tab", "list")
  if (w.page > 1) p.set("page", String(w.page))
  if (w.sort !== "date") p.set("sort", w.sort)
  const q = p.toString()
  return `/incidents${w.id ? `/${w.id}` : ""}${q ? `?${q}` : ""}`
}

export function IncidentsPage() {
  const { t, i18n } = useTranslation()
  const [w, setW] = useState<Where>(read)
  // Tabs, pages and incidents are steps the Back button should undo. Typing in
  // a filter is not.
  const go = (next: Partial<Where>, step = true) => {
    const n = { ...w, ...next }
    history[step ? "pushState" : "replaceState"](null, "", address(n))
    setW(n)
    if (step) document.querySelector(".ip")?.scrollTo(0, 0)
  }
  useEffect(() => {
    const on = () => setW(read())
    addEventListener("popstate", on)
    return () => removeEventListener("popstate", on)
  }, [])
  useEffect(() => {
    document.title = `${t("ip.title")} | DX-MAP`
  }, [t, i18n.language])
  const categories = useCategories()

  return (
    <div className="ip">
      <ConsentBanner />
      <header className="ip-top">
        <a className="ip-back" href="/">← {t("ip.back")}</a>
        <div className="ip-lang" role="group" aria-label={t("lang.label")}>
          {LOCALES.map((l) => (
            <button key={l} className={l === i18n.language ? "on" : ""} aria-pressed={l === i18n.language} onClick={() => applyLocale(l as Locale)}>{l.toUpperCase()}</button>
          ))}
        </div>
      </header>
      <main>
        {w.id ? (
          <article className="detail ip-file">
            <button className="back" onClick={() => go({ id: null, tab: "list" })}>{t("l.back")}</button>
            <IncidentFile key={w.id} id={w.id} categories={categories} full />
          </article>
        ) : (
          <>
            <h1>{t("ip.title")}</h1>
            <p className="ip-caveat">{t("ip.caveat")}</p>
            <div className="ip-tabs" role="tablist">
              {(["data", "list"] as const).map((x) => (
                <button key={x} role="tab" id={`tab-${x}`} aria-controls="ip-panel" aria-selected={w.tab === x} onClick={() => go({ tab: x })}>
                  {t(x === "data" ? "ip.tabData" : "ip.tabList")}
                </button>
              ))}
            </div>
            <FilterRow f={w.f} categories={categories} onChange={(f) => go({ f, page: 1 }, false)} />
            <div role="tabpanel" id="ip-panel" aria-labelledby={`tab-${w.tab}`}>
              {w.tab === "data" ? <Data f={w.f} categories={categories} /> : <List w={w} go={go} categories={categories} />}
            </div>
          </>
        )}
      </main>
      <footer className="ip-foot">
        <a href="/guide">{t("guide")}</a><a href="/privacy">{t("involved.privacy")}</a><a href="/terms">{t("involved.terms")}</a><a href="/impressum">{t("involved.impressum")}</a>
      </footer>
    </div>
  )
}

const useStats = (f: Filters) =>
  useQuery({ queryKey: ["stats", f], queryFn: () => api.incidentStats(f), staleTime: 60_000, placeholderData: (p: Stats | undefined) => p })

const countryName = (code: string, lang: string) => {
  try {
    return new Intl.DisplayNames([lang], { type: "region" }).of(code) ?? code
  } catch {
    return code
  }
}

function FilterRow({ f, categories, onChange }: { f: Filters; categories: Record<string, CategoryMeta>; onChange: (f: Filters) => void }) {
  const { t, i18n } = useTranslation()
  const stats = useStats(f)
  const [q, setQ] = useState(f.q)
  useEffect(() => setQ(f.q), [f.q])
  useEffect(() => {
    if (q === f.q) return
    const id = setTimeout(() => onChange({ ...f, q }), 350) // not one request per key
    return () => clearTimeout(id)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [q])
  const set = (k: keyof Filters) => (e: { target: { value: string } }) => onChange({ ...f, [k]: e.target.value })
  const countries = (stats.data?.countries ?? (f.country ? [f.country] : []))
    .map((c) => ({ c, name: countryName(c, i18n.language) }))
    .sort((a, b) => a.name.localeCompare(b.name, i18n.language))
  const today = new Date().toISOString().slice(0, 10)
  return (
    <div className="ip-filters" role="group" aria-label={t("f.label")}>
      <label>{t("f.from")}<input type="date" max={today} value={f.date_from.length === 10 ? f.date_from : ""} onChange={set("date_from")} /></label>
      <label>{t("f.to")}<input type="date" max={today} value={f.date_to.length === 10 ? f.date_to : ""} onChange={set("date_to")} /></label>
      <label>{t("f.category")}
        <select value={f.category} onChange={set("category")}>
          <option value="">{t("f.all")}</option>
          {Object.entries(categories).sort((a, b) => a[1].label.localeCompare(b[1].label)).map(([k, c]) => <option key={k} value={k}>{c.label}</option>)}
        </select>
      </label>
      <label>{t("f.country")}
        <select value={f.country} onChange={set("country")}>
          <option value="">{t("f.all")}</option>
          {countries.map(({ c, name }) => <option key={c} value={c}>{name}</option>)}
        </select>
      </label>
      <label>{t("f.placed")}
        <select value={f.placed} onChange={set("placed")}>
          <option value="">{t("f.all")}</option>
          <option value="yes">{t("f.placedYes")}</option>
          <option value="no">{t("f.placedNo")}</option>
        </select>
      </label>
      <label>{t("f.review")}
        <select value={f.review} onChange={set("review")}>
          <option value="">{t("f.all")}</option>
          <option value="human">{t("status.verified")}</option>
          <option value="sources">{t("status.sources")}</option>
          <option value="lead">{t("status.unverified")}</option>
        </select>
      </label>
      <label>{t("f.searchLabel")}<input type="search" value={q} placeholder={t("f.search")} maxLength={120} onChange={(e) => setQ(e.target.value)} /></label>
      <label className="ip-check"><input type="checkbox" checked={f.context} onChange={(e) => onChange({ ...f, context: e.target.checked })} /> {t("map.context")}</label>
      {toParams(f).size > 0 && <button className="linklike" onClick={() => onChange(NO_FILTERS)}>{t("f.clear")}</button>}
    </div>
  )
}

function Failed({ again }: { again: () => void }) {
  const { t } = useTranslation()
  return <p className="muted" role="alert">{t("ip.error")} <button className="linklike" onClick={again}>{t("ip.retry")}</button></p>
}

function Data({ f, categories }: { f: Filters; categories: Record<string, CategoryMeta> }) {
  const { t, i18n } = useTranslation()
  const q = useStats(f)
  const s = q.data
  const lang = i18n.language
  const label = (c: string) => categories[c]?.label ?? c
  const time = useMemo(() => {
    const days = Object.keys(s?.by_day ?? {}).sort()
    const bin = binFor(days)
    const cats = Object.keys(s?.by_category ?? {}).filter((c) => s?.category_by_day[c])
    return { days, bin, per: sumBins(s?.by_day ?? {}, bin), cats: cats.map((c) => ({ key: c, values: sumBins(s!.category_by_day[c], bin) })) }
  }, [s])
  if (q.isError && !s) return <Failed again={() => q.refetch()} />
  if (!s) return <p className="muted">{t("loadingShort")}</p>

  const num = (n: number) => n.toLocaleString(lang)
  const rows = (o: Record<string, number>, name: (k: string) => string, max = 99) => {
    const all = Object.entries(o).sort((a, b) => b[1] - a[1]).map(([key, n]) => ({ key, label: name(key), n }))
    const rest = all.slice(max).reduce((x, r) => x + r.n, 0)
    return rest ? [...all.slice(0, max), { key: "_rest", label: t("c.other"), n: rest }] : all
  }
  const tile = (name: string, n: number) => <div className="ip-tile"><span>{name}</span><b>{num(n)}</b></div>
  const known = Object.keys(s.by_country).filter(Boolean).length
  const byCat = rows(s.by_category, label)
  const byCountry = rows(s.by_country, (c) => (c ? countryName(c, lang) : t("c.notKnown")), 14)
  const byPlace = rows(s.by_place, (p) => p)
  const bySource = rows(s.by_source, (x) => sourceName(x, t))
  const byReview = rows(s.by_review as Record<string, number>, (r) => t(r === "human" ? "status.verified" : r === "sources" ? "status.sources" : "status.unverified"))
  const table = (r: { label: string; n: number }[]) => r.map((x) => [x.label, num(x.n)])
  const bins = [...new Set(time.days.map((d) => binStart(d, time.bin)))]
  return (
    <div className={q.isPlaceholderData ? "ip-stale" : undefined}>
      <div className="ip-tiles">
        {tile(t("k.incidents"), s.total)}
        {tile(t("k.links"), s.leads)}
        {tile(t("k.sources"), s.by_review.sources ?? 0)}
        {tile(t("k.human"), s.by_review.human ?? 0)}
        {tile(t("k.countries"), known)}
        {tile(t("k.unplaced"), s.unplaced)}
        <a className="btn" href={`/api/incidents/export.csv?${toParams(f)}`} download>{t("ip.csv")}</a>
      </div>
      <div className="ch-grid">
        <ChartCard wide title={t("c.time")} head={[t("c.period"), t("k.incidents")]}
          sub={<>{t(`c.timeSub.${time.bin}`)} {!!s.by_date_basis.collected && t("c.basis", { n: num(s.by_date_basis.collected), total: num(s.total) })}</>}
          rows={bins.map((b) => [binLabel(b, time.bin, lang), num(time.per[b])])}>
          <Columns values={time.per} days={time.days} bin={time.bin} />
        </ChartCard>
        <div className="ch-stack">
          <ChartCard title={t("c.category")} head={[t("f.category"), t("k.incidents")]} rows={table(byCat)}><Bars rows={byCat} /></ChartCard>
          <ChartCard title={t("c.review")} head={[t("f.review"), t("k.incidents")]} rows={table(byReview)}><Bars rows={byReview} /></ChartCard>
        </div>
        <ChartCard title={t("c.country")} head={[t("f.country"), t("k.incidents")]} rows={table(byCountry)}><Bars rows={byCountry} /></ChartCard>
        <ChartCard wide title={t("c.heat")} sub={t("c.heatSub")} head={[t("f.category"), ...bins.map((b) => binLabel(b, time.bin, lang))]}
          rows={time.cats.map((c) => [label(c.key), ...bins.map((b) => num(c.values[b] ?? 0))])}>
          <Heat rows={time.cats.map((c) => ({ ...c, label: label(c.key) }))} days={time.days} bin={time.bin} />
        </ChartCard>
        <ChartCard title={t("c.place")} sub={t("c.placeSub")} head={[t("table.place"), t("k.incidents")]} rows={table(byPlace)}><Bars rows={byPlace} /></ChartCard>
        <ChartCard title={t("c.source")} sub={t("c.sourceSub")} head={[t("c.source"), t("k.incidents")]} rows={table(bySource)}><Bars rows={bySource} /></ChartCard>
      </div>
    </div>
  )
}

function List({ w, go, categories }: { w: Where; go: (n: Partial<Where>, step?: boolean) => void; categories: Record<string, CategoryMeta> }) {
  const { t, i18n } = useTranslation()
  const q = useQuery({
    queryKey: ["incidents", w.f, w.page, w.sort],
    queryFn: () => api.incidents(w.f, w.page, w.sort),
    staleTime: 60_000,
    placeholderData: (p) => p,
  })
  if (q.isError && !q.data) return <Failed again={() => q.refetch()} />
  if (!q.data) return <p className="muted">{t("loadingShort")}</p>
  const pages = Math.max(1, Math.ceil(q.data.total / q.data.per_page))
  const num = (n: number) => n.toLocaleString(i18n.language)
  return (
    <div className={q.isPlaceholderData ? "ip-stale" : undefined}>
      <div className="ip-listbar">
        <span>{t("k.incidents")}: <b>{num(q.data.total)}</b></span>
        <label>{t("l.sort")}{" "}
          <select value={w.sort} onChange={(e) => go({ sort: e.target.value as Where["sort"], page: 1 }, false)}>
            <option value="date">{t("l.newest")}</option>
            <option value="coverage">{t("l.coverage")}</option>
          </select>
        </label>
      </div>
      {q.data.total === 0 && <p className="muted">{t("c.none")}</p>}
      <ul className="ip-list">
        {q.data.incidents.map((x) => (
          <li key={x.id}>
            <a href={address({ ...w, id: x.id })} onClick={(e) => {
              if (e.metaKey || e.ctrlKey || e.shiftKey || e.button) return // new tab stays a new tab
              e.preventDefault()
              go({ id: x.id })
            }}>
              <Row x={x} categories={categories} />
            </a>
          </li>
        ))}
      </ul>
      {pages > 1 && (
        <nav className="ip-pager">
          <button className="btn" disabled={w.page <= 1} onClick={() => go({ page: w.page - 1 })}>{t("l.prev")}</button>
          <span>{t("l.page", { n: num(w.page), m: num(pages) })}</span>
          <button className="btn" disabled={w.page >= pages} onClick={() => go({ page: w.page + 1 })}>{t("l.next")}</button>
        </nav>
      )}
    </div>
  )
}

function Row({ x, categories }: { x: Incident; categories: Record<string, CategoryMeta> }) {
  const { t, i18n } = useTranslation()
  const c = catKey(x.category)
  const colour = categories[c]?.color ?? "#8a97ac"
  return (
    <>
      <span className="ip-rt">{x.unread ? t("l.unread") : x.title}</span>
      <span className="ip-rm">
        <b style={{ color: lift(colour) }}><CatIcon k={c} small />{categories[c]?.label ?? x.category}</b>
        <span>{t(DATE_LABEL[x.date_basis])} {showDate(x.date, i18n.language)}</span>
        {x.place && x.place !== "user-reported" ? <span>{x.place}</span> : x.lat == null && <span>{t("l.noPlace")}</span>}
        {x.unread && <span>{Object.keys(x.lead_sources).map((k) => sourceName(k, t)).join(", ")}</span>}
        <span>{t("l.links", { n: x.n_leads + x.n_sources })}</span>
        <ReviewBadge r={{ status: x.review === "human" ? "verified" : "unverified", human_verified: x.review === "human", incident: x }} />
        {x.has_report && <span className="ip-nvs">{t("inc.nvs")}</span>}
      </span>
    </>
  )
}
