import { useState } from "react"
import { useTranslation } from "react-i18next"
import { VolunteerRules } from "./VolunteerRules"
import { api, type Report, type Rewrite } from "../../lib/api"

export const needsRewrite = (r: Report) => r.source === "user" && !r.rewritten_at

/** Confirming a person's report means rewriting it: names and personal data
 *  are taken out, and the original is overwritten. */
export function RewriteReport({ r, onDone, onDecline }: {
  r: Report
  onDone: (status: "verified" | "unverified") => void | Promise<void>
  onDecline: (status: "dismissed" | "irrelevant") => void | Promise<void>
}) {
  const { t } = useTranslation()
  const [text, setText] = useState<Rewrite>({
    title: r.title, reason: r.reason ?? r.body ?? "", evidence: r.evidence ?? "", impact: r.impact ?? "",
  })
  const [clean, setClean] = useState(false)
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState("")
  const run = async (fn: () => Promise<void>) => {
    setBusy(true)
    setErr("")
    try {
      await fn()
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e))
    } finally {
      setBusy(false)
    }
  }
  const publish = (status: "verified" | "unverified") => {
    if (!clean) return setErr(t("rw.needTick"))
    void run(async () => {
      await api.rewriteReport(r.id, text, status)
      await onDone(status)
    })
  }
  const field = (k: keyof Rewrite, rows: number, max: number) => (
    <label className="vr-note">
      {t(`rw.${k}`)}
      <textarea rows={rows} maxLength={max} value={text[k]} onChange={(e) => { setText({ ...text, [k]: e.target.value }); setClean(false) }} />
    </label>
  )
  return (
    <div className="rw">
      <p className="muted sm">{t("rw.hint")}</p>
      <VolunteerRules open={false} />
      {field("title", 2, 300)}
      {field("reason", 4, 500)}
      {field("evidence", 2, 1000)}
      {field("impact", 2, 1000)}
      <label className="rw-tick">
        <input type="checkbox" checked={clean} onChange={(e) => setClean(e.target.checked)} />
        <span>{t("rw.tick")}</span>
      </label>
      {err && <p className="err sm" role="alert">{err}</p>}
      <div className="vr-acts">
        <button className="btn ok" disabled={busy} onClick={() => publish("verified")}>{t("rw.confirm")}</button>
        <button className="btn" disabled={busy} onClick={() => publish("unverified")}>{t("vr.publish")}</button>
        <button className="btn no" disabled={busy} onClick={() => run(async () => onDecline("dismissed"))}>{t("mod.decline")}</button>
        <button className="btn" disabled={busy} onClick={() => run(async () => onDecline("irrelevant"))}>{t("mod.irrelevant")}</button>
      </div>
    </div>
  )
}
