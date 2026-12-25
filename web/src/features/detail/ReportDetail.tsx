import { useState } from "react"
import { useTranslation } from "react-i18next"
import type { Report, ReportStatus } from "../../lib/api"
import { previewFor, safeHttp } from "../../lib/source-preview"
import { CatIcon, ReviewBadge, hasText } from "../../lib/ui"
import { SourcePreview } from "../source/SourcePreview"
import { EntryReport } from "../entry/EntryReport"
import { RewriteReport, needsRewrite } from "../incidents/RewriteReport"
import { kindOf } from "../../lib/kinds"
import { certaintyOf } from "../../lib/certainty"
import { Mark } from "../../lib/Mark"
import { DetailHead } from "./DetailHead"

// One report from the review queue. Public incidents use IncidentFile.
export function ReportDetail({
  r,
  categories,
  canModerate,
  onModerate,
  onRewritten,
  onBack,
  onLocate,
}: {
  r: Report
  categories: Record<string, { label: string; color: string }>
  canModerate: boolean
  onModerate: (r: Report, status: ReportStatus) => void | Promise<void>
  onRewritten: () => void | Promise<void>
  onBack: () => void
  onLocate: (r: Report) => void
}) {
  const { t, i18n } = useTranslation()
  const [busy, setBusy] = useState<ReportStatus | null>(null)
  const cats = r.category.split(/[,|/]/).map((s) => s.trim().toLowerCase()).filter(Boolean)
  const act = async (status: ReportStatus) => {
    setBusy(status)
    try {
      await onModerate(r, status)
    } finally {
      setBusy(null)
    }
  }
  return (
    <div className="detail">
      <DetailHead onBack={onBack} />
      <div className="d-meta">
        #{String(r.id).padStart(4, "0")} · {t("detail.happened")} {new Date((r.occurred_at ?? r.created_at) * 1000).toLocaleDateString(i18n.language)}
        {r.place ? ` · ${r.place}` : ""}
      </div>
      <h3>{r.title}</h3>
      <p className="d-kind">
        <Mark kind={kindOf(r.category)} certainty={certaintyOf(r)} />
        <b>{t(`kind.${kindOf(r.category)}`)}</b>
      </p>
      <div className="d-tags">
        {cats.map((c) => (
          <span key={c} className="tag">
            <CatIcon k={c} small />
            {categories[c]?.label ?? c}
          </span>
        ))}
        <span className="tag"><ReviewBadge r={r} /></span>
        <span className="tag">{r.fuzzed ? t("detail.approx") : t("detail.exact")}</span>
      </div>
      {hasText(r.body) ? (
        <p className="d-body">{r.body}</p>
      ) : (
        !hasText(r.reason) && <p className="muted sm">{t("detail.noDescription")}</p>
      )}
      {hasText(r.reason) && (
        <>
          <div className="d-h">{t("detail.reason")}</div>
          <p className="muted d-body">{r.reason}</p>
        </>
      )}
      {hasText(r.impact) && (
        <>
          <div className="d-h">{t("detail.impact")}</div>
          <p className="muted d-body">{r.impact}</p>
        </>
      )}
      {hasText(r.evidence) && (
        <>
          <div className="d-h">{t("detail.evidence")}</div>
          <p className="muted sm d-body">{r.evidence}</p>
        </>
      )}
      {hasText(r.law) && (
        <>
          <div className="d-h">{t("detail.law")}</div>
          <p className="muted d-body">{r.law}</p>
        </>
      )}
      {(() => {
        const pv = previewFor(r.url)
        return pv ? <SourcePreview key={r.id} preview={pv} label={r.title} /> : null
      })()}
      <div className="d-actions">
        {r.lat != null && <button className="btn" onClick={() => onLocate(r)}>{t("detail.showOnMap")}</button>}
        {safeHttp(r.url) && (
          <a className="btn primary" href={safeHttp(r.url)!.href} target="_blank" rel="noopener noreferrer">
            {t("detail.openSource")}
          </a>
        )}
      </div>
      {canModerate && needsRewrite(r) && (
        <div className="d-mod">
          <div className="d-h">{t("rw.open")}</div>
          <RewriteReport key={r.id} r={r} onDone={onRewritten} onDecline={(s) => onModerate(r, s)} />
        </div>
      )}
      {canModerate && !needsRewrite(r) && (
        <div className="d-mod">
          <div className="d-h">{t("mod.title")}</div>
          <p className="muted sm">{t("mod.hint")}</p>
          <div className="d-actions">
            <button className="btn ok" disabled={!!busy} onClick={() => act("verified")}>
              {busy === "verified" ? "…" : t("mod.confirm")}
            </button>
            <button className="btn no" disabled={!!busy} onClick={() => act("dismissed")}>
              {busy === "dismissed" ? "…" : t("mod.decline")}
            </button>
          </div>
          <div className="d-actions">
            <button className="btn" disabled={!!busy} onClick={() => act("irrelevant")}>
              {busy === "irrelevant" ? "…" : t("mod.irrelevant")}
            </button>
            <button className="btn" disabled={!!busy} onClick={onBack}>{t("mod.pass")}</button>
          </div>
        </div>
      )}
      <EntryReport key={r.id} about={{ report_id: r.id }} />
    </div>
  )
}
