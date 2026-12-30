import { useState } from "react"
import { useQuery } from "@tanstack/react-query"
import { useTranslation } from "react-i18next"
import { ApiError, api, type CategoryMeta } from "../../lib/api"
import type { IncidentFile as File, Pin, Source } from "../../lib/incidents"
import { previewFor, safeHttp } from "../../lib/source-preview"
import { CatIcon, ReviewBadge, hasText, lift } from "../../lib/ui"
import { EntryReport } from "../entry/EntryReport"
import { SourcePreview } from "../source/SourcePreview"

const LINKS_SHOWN = 8
const splitCats = (c: string) => c.split(/[,|/]/).map((s) => s.trim().toLowerCase()).filter(Boolean)

/** A date as precise as the source: a year stays a year, a month a month. */
export function showDate(date: string, lang: string): string {
  const parts = date.split("-").length
  const d = new Date(date + "-01-01".slice((parts - 1) * 3) + "T12:00:00Z")
  const o: Intl.DateTimeFormatOptions =
    parts === 1 ? { year: "numeric" } : parts === 2 ? { year: "numeric", month: "long" } : { dateStyle: "medium" }
  return d.toLocaleDateString(lang, { ...o, timeZone: "UTC" })
}
/** Never lets a collection date pass for the day it happened. */
export const DATE_LABEL = { checked: "inc.happened", stated: "inc.stated", collected: "inc.collected" } as const

export const sourceName = (s: string, t: (k: string) => string) =>
  s === "user" ? t("src.user") : s === "rss" || s === "news" ? t("src.rss") : s === "youtube" ? "YouTube" : s.charAt(0).toUpperCase() + s.slice(1)

/** The NVS report itself. Also what a volunteer reads before approving one. */
export function ReportBody({ r, sources }: { r: { summary: string; targeted: string; outcome: string; unknowns: string[] | null }; sources: Source[] }) {
  const { t, i18n } = useTranslation()
  return (
    <>
      <p className="d-body">{r.summary}</p>
      <dl className="nvs-facts">
        <dt>{t("inc.targeted")}</dt>
        <dd>{r.targeted}</dd>
        <dt>{t("inc.outcome")}</dt>
        <dd>{r.outcome}</dd>
        {!!r.unknowns?.length && (
          <>
            <dt>{t("inc.unknowns")}</dt>
            <dd><ul>{r.unknowns.map((u) => <li key={u}>{u}</li>)}</ul></dd>
          </>
        )}
      </dl>
      <div className="d-h">{t("inc.sources")}</div>
      <ul className="link-list">
        {sources.map((s) => (
          <li key={s.url}>
            <Out url={s.url}>{s.title || s.url}</Out>
            <span className="ll-meta">{[s.publisher, s.published_on && showDate(s.published_on, i18n.language)].filter(Boolean).join(" · ")}</span>
            {s.supports && <span className="ll-note">{s.supports}</span>}
          </li>
        ))}
      </ul>
    </>
  )
}

/** Only plain http(s) addresses become links. */
export function Out({ url, children }: { url: string | null; children: string }) {
  const u = safeHttp(url)
  return u ? <a href={u.href} target="_blank" rel="noopener noreferrer">{children}</a> : <span>{children}</span>
}

/**
 * One incident: the NVS report if there is one, and every link about it.
 * `pin` shows what the map already knows while the rest loads.
 */
export function IncidentFile({ id, pin, categories, actions, full }: {
  id: number
  pin?: Pin
  categories: Record<string, CategoryMeta>
  actions?: (x: Pin) => React.ReactNode
  full?: boolean
}) {
  const { t, i18n } = useTranslation()
  const [allLinks, setAllLinks] = useState(false)
  const q = useQuery({ queryKey: ["incident", id], queryFn: () => api.incident(id), staleTime: 60_000 })
  const f: File | undefined = q.data
  const x: Pin | undefined = f ?? pin
  if (!x)
    return q.isError ? (
      q.error instanceof ApiError && q.error.status === 404 ? (
        <p className="muted">{t("inc.notFound")}</p>
      ) : (
        <p className="muted">{t("ip.error")} <button className="linklike" onClick={() => q.refetch()}>{t("ip.retry")}</button></p>
      )
    ) : (
      <p className="muted">{t("loadingShort")}</p>
    )

  const cats = splitCats(x.category)
  const colour = (c: string) => categories[c]?.color ?? "#8a97ac"
  const main = f?.leads.find((l) => l.id === f.report_id)
  // One list of everything that mentions it: report sources, pages the web
  // research found, then the posts we collected.
  const links = [
    ...[...(f?.sources ?? []), ...(f?.mentions ?? [])].map((s) => ({
      key: s.url, url: s.url, title: s.title || s.url,
      meta: [s.publisher, s.published_on && showDate(s.published_on, i18n.language)].filter(Boolean).join(" · "),
    })),
    ...(f?.leads ?? []).filter((l) => l.url).map((l) => ({
      key: `l${l.id}`, url: l.url!, title: l.title,
      meta: `${l.source_name || sourceName(l.source, t)} · ${new Date(l.created_at * 1000).toLocaleDateString(i18n.language, { dateStyle: "medium" })}`,
    })),
  ]
  const shown = allLinks ? links : links.slice(0, LINKS_SHOWN)
  const preview = previewFor(main?.url)
  const H = full ? "h1" : "h3"
  return (
    <>
      <div className="d-meta">
        #{String(x.id).padStart(4, "0")} · {t(DATE_LABEL[x.date_basis])} {showDate(x.date, i18n.language)}
        {x.place && x.place !== "user-reported" ? ` · ${x.place}` : x.lat == null ? ` · ${t("l.noPlace")}` : ""}
        {f?.unread && ` · ${Object.keys(f.lead_sources).map((k) => sourceName(k, t)).join(", ")}`}
      </div>
      <H className="d-title">{x.unread ? t("l.unread") : x.title}</H>
      <div className="d-tags">
        {cats.map((c) => (
          <span key={c} className="tag" style={{ background: `${colour(c)}33`, color: lift(colour(c)) }}>
            <CatIcon k={c} small />
            {categories[c]?.label ?? c}
          </span>
        ))}
        <span className="tag"><ReviewBadge r={{ status: x.review === "human" ? "verified" : "unverified", human_verified: x.review === "human", incident: x }} /></span>
        {x.lat != null && <span className="tag">{x.fuzzed ? t("detail.approx") : x.area_only ? t("inc.areaOnly") : x.town_centre ? t("inc.townCentre") : t("detail.exact")}</span>}
      </div>

      {f?.nvs_report ? (
        <section className="nvs">
          <h4>{t("inc.nvs")}</h4>
          {f.checked_at && <p className="muted sm">{t("inc.checkedOn", { date: new Date(f.checked_at * 1000).toLocaleDateString(i18n.language, { dateStyle: "medium" }) })}</p>}
          <ReportBody r={f.nvs_report} sources={f.sources} />
        </section>
      ) : (
        f && <p className="nvs-none">{t(x.unread ? "inc.unread" : main?.source === "user" ? "inc.noReportPerson" : "inc.noReport")}</p>
      )}

      {main && !f?.nvs_report && (
        <>
          {hasText(main.body) && main.body !== main.reason && <p className="d-body">{main.body}</p>}
          {(["reason", "impact", "evidence", "law"] as const).map(
            (k) =>
              hasText(main[k]) && (
                <div key={k}>
                  <div className="d-h">{t(`detail.${k}`)}</div>
                  <p className="muted d-body">{main[k]}</p>
                </div>
              )
          )}
        </>
      )}
      {preview && <SourcePreview key={x.id} preview={preview} label={x.title} />}

      {links.length > 0 && (
        <>
          <div className="d-h">{t("inc.links", { n: links.length })}</div>
          <ul className="link-list">
            {shown.map((l) => (
              <li key={l.key}>
                <Out url={l.url}>{l.title}</Out>
                <span className="ll-meta">{l.meta}</span>
              </li>
            ))}
          </ul>
          {shown.length < links.length && (
            <button className="btn sm" onClick={() => setAllLinks(true)}>{t("inc.showAll", { n: links.length })}</button>
          )}
        </>
      )}
      {actions?.(x)}
      <EntryReport key={x.id} about={{ incident_id: x.id }} />
    </>
  )
}
