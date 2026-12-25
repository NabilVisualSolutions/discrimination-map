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
  return (
            <>
              <VolunteerRules />
              {(loading) && <p className="muted">{t("loadingShort")}</p>}
              {!loading && waiting + queue.length === 0 && <p className="muted">{t("review.empty")}</p>}
              {filed.length > 0 && (
                <>
                  <h3>{t("vr.people")} ({filedTotal})</h3>
                  <p className="muted sm">{t("vr.peopleHint")}</p>
                </>
              )}
              {[...filed, null, ...queue].map((r) => {
                if (r === null)
                  return (
                    <div key="split">
                      <VolunteerReview categories={categories} onDecided={onDecided} />
                      {queue.length > 0 && (
                        <>
                          <h3>{t("vr.leads")}</h3>
                          <p className="muted sm">{t("review.hint")}</p>
                        </>
                      )}
                    </div>
                  )
                return (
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
              })}
            </>
  )
}
