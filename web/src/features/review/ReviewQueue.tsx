import { useState } from "react"
import { useTranslation } from "react-i18next"
import type { CategoryMeta, Report, ReportStatus } from "../../lib/api"
import { ReviewBadge } from "../../lib/ui"
import { kindOf } from "../../lib/kinds"
import { certaintyOf } from "../../lib/certainty"
import { Mark } from "../../lib/Mark"
import { sourceName } from "../incidents/IncidentFile"
import { needsRewrite } from "../incidents/RewriteReport"
import { VolunteerRules } from "../incidents/VolunteerRules"
import { VolunteerReview } from "../incidents/VolunteerReview"

type Work = "people" | "drafts" | "leads"

export function ReviewQueue({
  categories,
  filed,
  filedTotal,
  queue,
  waiting,
  loading,
  onOpen,
  onModerate,
  onDecided,
}: {
  categories: Record<string, CategoryMeta>
  filed: Report[]
  filedTotal: number | undefined
  queue: Report[]
  waiting: number
  loading: boolean
  onOpen: (r: Report) => void
  onModerate: (r: Report, status: ReportStatus) => void | Promise<void>
  onDecided: () => void
}) {
  const { t, i18n } = useTranslation()
  const fmtDate = (ts: number) => new Date(ts * 1000).toLocaleString(i18n.language, { dateStyle: "short", timeStyle: "short" })
  const when = (r: Report) => r.occurred_at ?? r.created_at
  // Three kinds of work, one at a time. Until one is picked: the first that has any.
  const drafts = Math.max(0, waiting - (filedTotal ?? 0))
  const [picked, setPicked] = useState<Work | null>(null)
  const work: Work = picked ?? ((filedTotal ?? 0) > 0 ? "people" : drafts > 0 ? "drafts" : "leads")
  const counts: Record<Work, number> = { people: filedTotal ?? 0, drafts, leads: queue.length }
  const row = (r: Report) => (
                  <div key={r.id} className="qrow">
                    <button className="qrow-main" onClick={() => onOpen(r)}>
                      <Mark kind={kindOf(r.category)} certainty={certaintyOf(r)} size={28} />
                      <span className="row-main">
                        <span className="row-t">{r.title}</span>
                        <span className="row-m">
                          <b>{t(`kind.${kindOf(r.category)}`)}</b>
                          {" · "}
                          <ReviewBadge r={r} />
                          {" · "}
                          {r.source === "user" ? sourceName("user", t) : r.place || "—"}
                          {" · "}
                          {fmtDate(when(r))}
                        </span>
                      </span>
                    </button>
                    <div className="qrow-acts">
                      {needsRewrite(r) ? (
                        <button className="btn ok sm" onClick={() => onOpen(r)}>{t("rw.open")}</button>
                      ) : (
                        <button className="btn ok sm" onClick={() => onModerate(r, "verified")}>{t("mod.confirm")}</button>
                      )}
                      {!needsRewrite(r) && r.status === "pending" && <button className="btn sm" onClick={() => onModerate(r, "unverified")}>{t("vr.publish")}</button>}
                      <button className="btn no sm" onClick={() => onModerate(r, "dismissed")}>{t("mod.decline")}</button>
                      <button className="btn sm" onClick={() => onModerate(r, "irrelevant")}>{t("mod.irrelevant")}</button>
                    </div>
                  </div>
  )
  return (
    <>
      <VolunteerRules />
      <div className="chips" role="group" aria-label={t("vr.work")}>
        {(Object.keys(counts) as Work[]).map((w) => (
          <button key={w} type="button" className="chip" aria-pressed={work === w} onClick={() => setPicked(w)}>
            {t(w === "people" ? "vr.people" : w === "drafts" ? "vr.drafts" : "vr.leads")} ({counts[w]})
          </button>
        ))}
      </div>
      {loading && <p className="muted">{t("loadingShort")}</p>}
      {!loading && counts[work] === 0 && <p className="muted">{t("review.empty")}</p>}
      {work === "people" && filed.length > 0 && (
        <>
          <p className="muted sm">{t("vr.peopleHint")}</p>
          {filed.map(row)}
        </>
      )}
      {/* stays mounted, so a comment being written survives a look at another list */}
      <div hidden={work !== "drafts"}>
        <VolunteerReview categories={categories} onDecided={onDecided} />
      </div>
      {work === "leads" && queue.length > 0 && (
        <>
          <p className="muted sm">{t("review.hint")}</p>
          {queue.map(row)}
        </>
      )}
    </>
  )
}
