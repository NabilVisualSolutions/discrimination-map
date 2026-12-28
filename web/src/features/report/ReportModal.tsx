import { useEffect, useRef, useState } from "react"
import { useTranslation } from "react-i18next"
import { api, ApiError, type CategoryMeta, type NewReport } from "../../lib/api"
import { rememberReport } from "../../lib/mine"
import { kindOf } from "../../lib/kinds"
import { Mark } from "../../lib/Mark"
import { AIMED_AT } from "../shell/Filters"
import { Honeypot, Turnstile, turnstileEnabled } from "../../lib/botguard"

// Anonymous incident report in three steps — no account. New reports POST to /api/reports;
// the same device can edit for one hour (token kept in localStorage, window
// enforced by the backend). One or more categories. The reporter can set
// when the incident happened (past events allowed). Sensitive categories
// get an explicit consent gate. Fully localised (en/de/fr/ar).

// Keep in step with SENSITIVE in backend/security.py.
const SENSITIVE = new Set(["sexual_violence", "harassment"])
type Step = 1 | 2 | 3 | "done"
/** What happened, in the order offered. "Far-right context" is for collected posts, not for reporters. */
const HAPPENED = ["violence", "sexual_violence", "threat", "harassment", "arson", "banned_symbol", "propaganda", "incitement", "holocaust_denial", "assembly", "banned_org", "neo_nazi", "other", "solidarity_event"]
type Picked = { lat: number; lon: number; label: string }

function toLocalInput(d: Date) {
  const p = (n: number) => String(n).padStart(2, "0")
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}T${p(d.getHours())}:${p(d.getMinutes())}`
}

export function ReportModal({
  categories,
  editId,
  editToken,
  presetLat,
  presetLon,
  presetCategory,
  onClose,
  onSaved,
}: {
  categories: Record<string, CategoryMeta>
  editId?: number
  editToken?: string
  presetLat?: number
  presetLon?: number
  /** Opens the form with this category ticked (the "Spot a banned symbol" button). */
  presetCategory?: string
  onClose: () => void
  onSaved?: () => void
}) {
  const { t, i18n } = useTranslation()
  const isEdit = !!editId && !!editToken

  const [step, setStep] = useState<Step>(1)
  const [loading, setLoading] = useState(isEdit)
  const [cats, setCats] = useState<Set<string>>(() => new Set(presetCategory ? [presetCategory] : []))
  const [title, setTitle] = useState("")
  const [reason, setReason] = useState("")
  const [evidence, setEvidence] = useState("")
  const [impact, setImpact] = useState("")
  const [occurred, setOccurred] = useState(() => toLocalInput(new Date()))
  const [placeQ, setPlaceQ] = useState("")
  const [hits, setHits] = useState<Picked[]>([])
  const [geoBusy, setGeoBusy] = useState(false)
  const [picked, setPicked] = useState<Picked | null>(
    presetLat != null && presetLon != null
      ? { lat: presetLat, lon: presetLon, label: `${presetLat.toFixed(4)}, ${presetLon.toFixed(4)}` }
      : null
  )
  const [sensitiveOk, setSensitiveOk] = useState(false)
  // Exact spot or only the area: the reporter decides. "Area" is preselected
  // for sensitive categories only; elsewhere nothing is chosen for them.
  const [blurPicked, setBlurChoice] = useState<boolean | null>(null)
  const [err, setErr] = useState("")
  const [busy, setBusy] = useState(false)
  const [result, setResult] = useState<{ id: number; status: string; edit_token: string } | null>(null)
  const [hp, setHp] = useState("")
  // Turnstile tokens are single-use: the widget remounts after every submit.
  const [botToken, setBotToken] = useState<string | null>(null)
  const [widgetKey, setWidgetKey] = useState(0)

  const isSensitive = [...cats].some((c) => SENSITIVE.has(c))
  const blurChoice = blurPicked ?? (isSensitive ? true : null)
  const showExact = blurChoice === false
  const toggleCat = (k: string) =>
    setCats((s) => {
      const n = new Set(s)
      n.has(k) ? n.delete(k) : n.add(k)
      return n
    })

  // Closing a form with typed-in text asks first (in-app, not window.confirm).
  const [touched, setTouched] = useState(false)
  const [askDiscard, setAskDiscard] = useState(false)
  const dirty = touched && step !== "done" && !result
  const requestClose = () => (dirty ? setAskDiscard(true) : onClose())
  const closeRef = useRef({ requestClose, askDiscard })
  closeRef.current = { requestClose, askDiscard }

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== "Escape") return
      if (closeRef.current.askDiscard) setAskDiscard(false)
      else closeRef.current.requestClose()
    }
    document.addEventListener("keydown", onKey)
    return () => document.removeEventListener("keydown", onKey)
  }, [])

  useEffect(() => {
    if (!isEdit) return
    let cancelled = false
    ;(async () => {
      try {
        const r = await api.ownReport(editId!, editToken!)
        if (cancelled) return
        setCats(new Set(r.category.split(/[,|/]/).map((s) => s.trim()).filter(Boolean)))
        setTitle(r.title)
        setReason(r.reason ?? "")
        setEvidence(r.evidence ?? "")
        setImpact(r.impact ?? "")
        setBlurChoice(!r.show_exact)
        if (r.occurred_at) setOccurred(toLocalInput(new Date(r.occurred_at * 1000)))
        if (r.lat != null && r.lon != null)
          setPicked({ lat: r.lat, lon: r.lon, label: r.place || `${r.lat.toFixed(3)}, ${r.lon.toFixed(3)}` })
      } catch {
        if (!cancelled) setErr(t("rm.loadErr"))
      } finally {
        if (!cancelled) setLoading(false)
      }
    })()
    return () => {
      cancelled = true
    }
  }, [isEdit, editId, editToken, t])

  const geocode = async () => {
    if (placeQ.trim().length < 2) return
    setGeoBusy(true)
    setErr("")
    try {
      setHits((await api.geocode(placeQ.trim())).slice(0, 6))
    } catch {
      setErr(t("rm.errGeo"))
    } finally {
      setGeoBusy(false)
    }
  }

  const useMyLocation = () => {
    if (!navigator.geolocation) return
    navigator.geolocation.getCurrentPosition(
      (p) => setPicked({ lat: p.coords.latitude, lon: p.coords.longitude, label: t("rm.myLoc") }),
      () => setErr(t("rm.errLoc")),
      { enableHighAccuracy: true }
    )
  }

  const occurredTs = Math.floor(new Date(occurred).getTime() / 1000)
  const occurredValid = Number.isFinite(occurredTs) && occurredTs <= Math.floor(Date.now() / 1000) + 86400

  const whatOk = cats.size > 0 && title.trim().length >= 3 && reason.trim().length >= 3
  const whereOk = !!picked && (isEdit || occurredValid) && blurChoice !== null
  const canSubmit = whatOk && whereOk && (!isSensitive || sensitiveOk) && (isEdit || !turnstileEnabled || !!botToken)
  const go = (next: 1 | 2 | 3) => {
    setErr("")
    setStep(next)
  }
  const next = () => {
    if (step === 1) return whatOk ? go(2) : setErr(t("rm.needWhat"))
    if (step === 2) return whereOk ? go(3) : setErr(t("rm.needWhere"))
  }
  const modalRef = useRef<HTMLDivElement>(null)
  useEffect(() => {
    modalRef.current?.scrollTo(0, 0)
    modalRef.current?.focus()
  }, [step])
  const catLabel = (k: string) => categories[k]?.label ?? k
  const option = (k: string, mark: boolean) => (
    <label key={k} className={`rm-catopt${cats.has(k) ? " on" : ""}`}>
      <input type="checkbox" checked={cats.has(k)} onChange={() => toggleCat(k)} />
      {mark && <Mark kind={kindOf(k)} size={22} />}
      <span>{catLabel(k)}</span>
    </label>
  )

  const submit = async () => {
    if (!canSubmit || !picked) return
    setBusy(true)
    setErr("")
    const categoryStr = [...cats].join(",")
    try {
      if (isEdit) {
        await api.editOwnReport(editId!, editToken!, {
          title: title.trim(),
          reason: reason.trim(),
          evidence: evidence.trim() || undefined,
          impact: impact.trim() || undefined,
          category: categoryStr,
          show_exact: showExact,
        })
        setResult({ id: editId!, status: "updated", edit_token: editToken! })
      } else {
        const payload: NewReport = {
          title: title.trim(),
          reason: reason.trim(),
          evidence: evidence.trim() || undefined,
          impact: impact.trim() || undefined,
          category: categoryStr,
          lat: picked.lat,
          lon: picked.lon,
          occurred_at: occurredTs,
          show_exact: showExact,
          hp_contact: hp,
          turnstile_token: botToken ?? "",
        }
        const r = await api.createReport(payload)
        rememberReport(r.id, r.edit_token)
        setResult(r)
      }
      setStep("done")
      onSaved?.()
    } catch (e) {
      setErr(
        e instanceof ApiError && e.status === 409 && isEdit
          ? t("rm.errWindowClosed")
          : e instanceof ApiError && e.status === 409
            ? t("rm.errDup")
            : e instanceof ApiError
              ? e.message
              : t("rm.errGeneric")
      )
    } finally {
      setBusy(false)
      setBotToken(null)
      setWidgetKey((k) => k + 1)
    }
  }

  return (
    <div className="modal-scrim" onClick={requestClose}>
      <div className="modal" ref={modalRef} tabIndex={-1} role="dialog" aria-modal="true" aria-labelledby="rm-h" onClick={(e) => e.stopPropagation()} onInput={() => setTouched(true)}>
        {askDiscard && (
          <div className="rm-consent rm-discard" role="alertdialog" aria-labelledby="rm-discard-t" aria-describedby="rm-discard-b">
            <strong id="rm-discard-t">{t("form.discardTitle")}</strong>
            <p id="rm-discard-b" className="rm-p">{t("form.discardBody")}</p>
            <div className="btnrow">
              <button type="button" className="btn" autoFocus onClick={() => setAskDiscard(false)}>{t("form.keep")}</button>
              <button type="button" className="btn no" onClick={onClose}>{t("form.discard")}</button>
            </div>
          </div>
        )}
        {step === "done" && result ? (
          <>
            <div className="rm-kicker rm-kicker-ok">
              {t("rm.doneKicker", { id: String(result.id).padStart(4, "0") })}
            </div>
            <h2 className="rm-h2" id="rm-h">{isEdit ? t("rm.doneEdit") : t("rm.doneNew")}</h2>
            <p className="rm-p">
              {result.status === "pending" ? t("rm.doneBodyPending") : t("rm.doneBodyLead")} {showExact ? t("rm.doneExact") : t("rm.doneFuzz")}
            </p>
            {!isEdit && (
              <div className="rm-token">
                <div className="rm-token-h">{t("rm.editLinkLabel")}</div>
                {`${location.origin}/#report=${result.id}&token=${result.edit_token}`}
              </div>
            )}
            <div className="btnrow" style={{ marginTop: 14 }}>
              <button type="button" className="btn primary" onClick={onClose}>{t("rm.close")}</button>
            </div>
          </>
        ) : loading ? (
          <p className="rm-p">{t("rm.loading")}</p>
        ) : (
          <>
            <div className="rm-kicker">{t("rm.step", { n: step })}</div>
            <div className="rm-bar" aria-hidden><i style={{ width: `${(Number(step) / 3) * 100}%` }} /></div>
            <h2 className="rm-h2" id="rm-h">{step === 1 ? t(isEdit ? "rm.titleEdit" : "rm.titleNew") : t(step === 2 ? "rm.stepWhere" : "rm.stepCheck")}</h2>

            {step === 1 && (
              <>
                <p className="rm-p">{isEdit ? t("rm.editWindowNote") : t("rm.intro")}</p>
                <fieldset className="rm-set">
                  <legend>{t("filter.kinds")} <span className="rm-hint">{t("rm.catMulti")}</span></legend>
                  <div className="rm-catgrid">{HAPPENED.filter((k) => categories[k]).map((k) => option(k, true))}</div>
                </fieldset>
                <fieldset className="rm-set">
                  <legend>{t("filter.aimed")} <span className="rm-hint">{t("rm.optional")}</span></legend>
                  <div className="rm-catgrid">{AIMED_AT.filter((k) => categories[k]).map((k) => option(k, false))}</div>
                </fieldset>
                <div className="field">
                  <label htmlFor="rm-title">{t("rm.fTitle")}</label>
                  <input id="rm-title" value={title} onChange={(e) => setTitle(e.target.value)} placeholder={t("rm.fTitlePh")} maxLength={300} />
                </div>
                <div className="field">
                  <label htmlFor="rm-what">{t("rm.fWhat")}</label>
                  <textarea id="rm-what" value={reason} onChange={(e) => setReason(e.target.value)} rows={4} maxLength={500} placeholder={t("rm.fWhatPh")} />
                </div>
              </>
            )}

            {step === 2 && (
              <>
                <div className="field">
                  <label htmlFor="rm-where">{t("rm.fWhere")}</label>
                  {isEdit ? (
                    <div className="rm-picked">
                      <span className="rm-tick">✓</span>
                      <span className="grow">{picked?.label ?? "—"}</span>
                      <span className="rm-hint">{t("rm.locLocked")}</span>
                    </div>
                  ) : (
                    <>
                      <div className="rm-row">
                        <input
                          id="rm-where"
                          value={placeQ}
                          onChange={(e) => setPlaceQ(e.target.value)}
                          onKeyDown={(e) => e.key === "Enter" && (e.preventDefault(), geocode())}
                          placeholder={t("rm.fWherePh")}
                        />
                        <button type="button" className="btn" onClick={geocode} disabled={geoBusy}>
                          {geoBusy ? "…" : t("rm.search")}
                        </button>
                      </div>
                      <button type="button" className="linklike rm-loc" onClick={useMyLocation}>{t("rm.myLoc")}</button>
                      {hits.length > 0 && (
                        <div className="rm-hits">
                          {hits.map((h) => (
                            <button
                              key={h.label + h.lat}
                              type="button"
                              onClick={() => {
                                setPicked(h)
                                setHits([])
                                setTouched(true)
                              }}
                            >
                              {h.label}
                            </button>
                          ))}
                        </div>
                      )}
                      {picked && (
                        <div className="rm-picked">
                          <span className="rm-tick">✓</span>
                          <span className="grow">{picked.label}</span>
                          <button type="button" className="btn sm" onClick={() => setPicked(null)}>{t("rm.change")}</button>
                        </div>
                      )}
                    </>
                  )}
                </div>

                <fieldset className="rm-set">
                  <legend>{t("rm.placeQ")}</legend>
                  {[false, true].map((area) => (
                    <label key={String(area)} className={`rm-choice${blurChoice === area ? " on" : ""}`}>
                      <input type="radio" name="rm-place" checked={blurChoice === area} onChange={() => { setBlurChoice(area); setTouched(true) }} />
                      <span>
                        <b>{t(area ? "rm.placeArea" : "rm.placeExact")}</b>
                        <span className="rm-hint">{t(area ? "rm.placeAreaHint" : "rm.placeExactHint")}</span>
                      </span>
                    </label>
                  ))}
                </fieldset>

                {!isEdit && (
                  <div className="field">
                    <label htmlFor="rm-when">{t("rm.fWhen")} <span className="rm-hint">{t("rm.fWhenHint")}</span></label>
                    <input id="rm-when" type="datetime-local" value={occurred} max={toLocalInput(new Date())} onChange={(e) => setOccurred(e.target.value)} />
                  </div>
                )}
              </>
            )}

            {step === 3 && (
              <>
                <dl className="rm-summary">
                  <dt>{t("filter.kinds")}</dt>
                  <dd>{[...cats].map(catLabel).join(", ")}</dd>
                  <dt>{t("rm.fTitle")}</dt>
                  <dd dir="auto">{title}</dd>
                  <dt>{t("rm.fWhat")}</dt>
                  <dd dir="auto">{reason}</dd>
                  <dt>{t("rm.fWhere")}</dt>
                  <dd>{picked?.label} · {t(showExact ? "rm.placeExact" : "rm.placeArea")}</dd>
                  {!isEdit && (
                    <>
                      <dt>{t("rm.fWhen")}</dt>
                      <dd>{new Date(occurred).toLocaleString(i18n.language, { dateStyle: "medium", timeStyle: "short" })}</dd>
                    </>
                  )}
                </dl>
                <div className="field">
                  <label htmlFor="rm-evidence">{t("rm.fEvidence")}</label>
                  <input id="rm-evidence" value={evidence} onChange={(e) => setEvidence(e.target.value)} placeholder={t("rm.fEvidencePh")} maxLength={1000} />
                </div>
                <div className="field">
                  <label htmlFor="rm-impact">{t("rm.fImpact")}</label>
                  <input id="rm-impact" value={impact} onChange={(e) => setImpact(e.target.value)} placeholder={t("rm.fImpactPh")} maxLength={1000} />
                </div>
                {isSensitive && (
                  <div className="rm-consent">
                    <b>{t("rm.sensitiveTitle")}</b> {t("rm.sensitiveBody")}
                    <label className="rm-consent-row">
                      <input type="checkbox" checked={sensitiveOk} onChange={(e) => setSensitiveOk(e.target.checked)} />
                      {t("rm.sensitiveOk")}
                    </label>
                  </div>
                )}
                <Honeypot value={hp} onChange={setHp} />
                {!isEdit && <Turnstile key={widgetKey} onToken={setBotToken} />}
              </>
            )}

            {err && <p className="rm-err" role="alert">{err}</p>}

            <div className="btnrow rm-actions">
              {step === 1 ? (
                <button type="button" className="btn" onClick={requestClose}>{t("rm.cancel")}</button>
              ) : (
                <button type="button" className="btn" onClick={() => go(step === 3 ? 2 : 1)}>{t("back")}</button>
              )}
              {step === 3 ? (
                <button type="button" className="btn-report" onClick={submit} disabled={!canSubmit || busy}>
                  {busy ? t("rm.sending") : isEdit ? t("rm.submitEdit") : t("rm.submitNew")}
                </button>
              ) : (
                <button type="button" className="btn primary" onClick={next}>{t("rm.next")}</button>
              )}
            </div>
          </>
        )}
      </div>
    </div>
  )
}
