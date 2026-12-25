import { useState } from "react"
import { useQuery } from "@tanstack/react-query"
import { useTranslation } from "react-i18next"
import { api, type CategoryMeta } from "../../lib/api"
import type { ReadyDraft } from "../../lib/incidents"
import { Out, ReportBody, showDate } from "./IncidentFile"

/** Investigated incidents. A volunteer's tap is what puts one live. */
export function VolunteerReview({ categories, onDecided }: { categories: Record<string, CategoryMeta>; onDecided: () => void }) {
  const { t } = useTranslation()
  const q = useReadyDrafts(true)
  const drafts = q.data ?? []
  if (drafts.length === 0) return null
  return (
    <section>
      <h3>{t("vr.title")} ({drafts.length})</h3>
      <p className="muted sm">{t("vr.hint")}</p>
      {drafts.map((d) => (
        <Draft key={d.id} d={d} categories={categories} onDecided={async () => { await q.refetch(); onDecided() }} />
      ))}
    </section>
  )
}

export const useReadyDrafts = (enabled: boolean) =>
  useQuery({ queryKey: ["ready-drafts"], queryFn: api.readyDrafts, enabled, staleTime: 30_000, refetchInterval: 60_000 })

function Draft({ d, categories, onDecided }: { d: ReadyDraft; categories: Record<string, CategoryMeta>; onDecided: () => void }) {
  const { t, i18n } = useTranslation()
  const [note, setNote] = useState("")
  const [namesOk, setNamesOk] = useState(false)
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState("")
  const p = d.payload
  const act = async (action: "approve" | "refuse" | "comment") => {
    if (action === "comment" && note.trim().length < 3) return setErr(t("vr.needComment"))
    if (action === "approve" && !namesOk) return setErr(t("vr.needNames"))
    setBusy(true)
    setErr("")
    try {
      await api.decideDraft(d, action, note.trim(), namesOk)
      onDecided()
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e))
      setBusy(false)
    }
  }
  return (
    <article className="card vr">
      <span className="tag">{t(d.live ? "vr.update" : "vr.new")}</span>
      <h4>{p.title}</h4>
      <p className="ll-meta">
        {showDate(p.occurred_on, i18n.language)} · {p.place} · {p.category.split(",").map((c) => categories[c]?.label ?? c).join(", ")}
      </p>
      {p.private_place && <p className="nvs-none">{t("vr.private")}</p>}
      <ReportBody r={p} sources={p.sources} />
      {d.research && (
        <details className="vr-research">
          <summary>{t("vr.research", { n: d.research.searches.length, m: d.research.findings.length })}</summary>
          <ul className="link-list">
            {d.research.findings.map((f) => (
              <li key={f.url}><Out url={f.url}>{f.title}</Out><span className="ll-note">{f.publisher}: {f.says}</span></li>
            ))}
          </ul>
          {([["vr.disagree", d.research.disagreements], ["vr.notFound", d.research.not_found]] as const).map(
            ([k, list]) => list.length > 0 && (
              <div key={k}><div className="d-h">{t(k)}</div><ul className="link-list">{list.map((x) => <li key={x}>{x}</li>)}</ul></div>
            )
          )}
        </details>
      )}
      {d.checks.map((c, i) => (
        <div key={i}>
          <div className="d-h">{t("vr.checker")}</div>
          <p className="muted d-body">{c.notes}</p>
        </div>
      ))}
      {d.comments.length > 0 && (
        <>
          <div className="d-h">{t("vr.earlier")}</div>
          <ul className="link-list">{d.comments.map((c, i) => <li key={i}>{c.text}</li>)}</ul>
        </>
      )}
      <label className="vr-note">
        {t("vr.commentLabel")}
        <textarea rows={2} maxLength={1000} value={note} onChange={(e) => setNote(e.target.value)} />
      </label>
      <label className="rw-tick">
        <input type="checkbox" checked={namesOk} onChange={(e) => setNamesOk(e.target.checked)} />
        <span>{t("vr.names")}</span>
      </label>
      {err && <p className="err sm" role="alert">{err}</p>}
      <div className="vr-acts">
        <button className="btn ok" disabled={busy} onClick={() => act("approve")}>{t("vr.approve")}</button>
        <button className="btn no" disabled={busy} onClick={() => act("refuse")}>{t("vr.refuse")}</button>
        <button className="btn" disabled={busy} onClick={() => act("comment")}>{t("vr.comment")}</button>
      </div>
    </article>
  )
}
