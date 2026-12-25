import { Fragment, useState, type FormEvent } from "react"
import { useTranslation } from "react-i18next"
import { api } from "../../lib/api"
import { Honeypot, Turnstile, turnstileEnabled } from "../../lib/botguard"
import { analyticsAvailable, clearConsent } from "../../lib/analytics"
import { OfferForm, type Offer } from "./OfferForm"

type Way = "review" | Offer
const WAYS: Way[] = ["review", "translator", "coder", "organization", "other"]

export function HelpOut({
  me,
  onChanged,
  onGoReview,
  onReport,
}: {
  me: { email: string; role: string; verified?: boolean } | null
  onChanged: () => void | Promise<void>
  onGoReview: () => void
  onReport: () => void
}) {
  const { t } = useTranslation()
  // The mailbox check and a sign-in both belong to the review card, so it opens for them.
  const [way, setWay] = useState<Way | null>(() => (new URLSearchParams(location.search).has("verified") ? "review" : null))
  const [mode, setMode] = useState<"signup" | "signin">("signup")
  const [name, setName] = useState("")
  const [email, setEmail] = useState("")
  const [password, setPassword] = useState("")
  const [message, setMessage] = useState("")
  const [accept, setAccept] = useState(false)
  const [err, setErr] = useState("")
  const [busy, setBusy] = useState(false)
  const [hp, setHp] = useState("")
  const [botToken, setBotToken] = useState<string | null>(null)
  const [widgetKey, setWidgetKey] = useState(0)
  // Two-step sign-in: the server asks for a code only after a right password.
  const [code, setCode] = useState("")
  const [needCode, setNeedCode] = useState(false)
  // Mailbox check: the link in the mail lands on /?verified=1|0.
  const [verifyNote, setVerifyNote] = useState(() => {
    const v = new URLSearchParams(window.location.search).get("verified")
    return v === "1" ? "involved.verifiedOk" : v === "0" ? "involved.verifiedBad" : ""
  })
  const resend = async () => {
    try {
      await api.resendVerification()
      setVerifyNote("involved.verifySent")
    } catch (e3) {
      setErr(e3 instanceof Error ? e3.message : String(e3))
    }
  }

  const submit = async (e: FormEvent) => {
    e.preventDefault()
    setErr("")
    if (mode === "signup" && turnstileEnabled && !botToken) {
      setErr(t("involved.botWait"))
      return
    }
    if (mode === "signup" && !accept) {
      setErr(t("involved.mustAccept"))
      return
    }
    setBusy(true)
    try {
      if (mode === "signup") {
        await api.signup({ name, email, password, message, accept, hp_contact: hp, turnstile_token: botToken ?? "" })
        // Sign-up answers the same for a new and a registered email (so it
        // cannot be used to list accounts) and no longer signs anyone in.
        try {
          await api.login(email, password)
        } catch {
          throw new Error(t("involved.signupExisting"))
        }
      } else await api.login(email, password, code)
      setPassword("")
      setCode("")
      setNeedCode(false)
      await onChanged()
    } catch (e2) {
      const m = e2 instanceof Error ? e2.message : String(e2)
      if (m === "TOTP_REQUIRED" || m === "TOTP_INVALID") {
        setNeedCode(true)
        setErr(t(m === "TOTP_REQUIRED" ? "involved.codeNeeded" : "involved.codeWrong"))
      } else {
        setErr(m)
      }
    } finally {
      setBusy(false)
      setBotToken(null)
      setWidgetKey((k) => k + 1)
    }
  }
  const logout = async () => {
    await api.logout()
    await onChanged()
  }

  const isReviewer = me?.role === "ADMIN" || me?.role === "VERIFIER"

  return (
    <>
      <h2>{t("involved.title")}</h2>

      {me && isReviewer && (
        <div className="card">
          <div className="card-t">{t("involved.signedInReviewer", { email: me.email, role: me.role })}</div>
          <div className="d-actions" style={{ marginTop: 10 }}>
            <button className="btn primary" onClick={onGoReview}>{t("involved.reviewerCta")}</button>
            <button className="btn" onClick={logout}>{t("involved.logout")}</button>
          </div>
        </div>
      )}

      {verifyNote && (
        <div className="card" role="status">
          <p className="muted sm">{t(verifyNote)}</p>
        </div>
      )}

      {me && !isReviewer && me.verified === false && (
        <div className="card">
          <div className="card-t">{t("involved.verifyPending")}</div>
          <p className="muted sm">{t("involved.verifyBody")}</p>
          <div className="d-actions" style={{ marginTop: 10 }}>
            <button className="btn" onClick={resend}>{t("involved.verifyResend")}</button>
          </div>
        </div>
      )}

      {me && !isReviewer && (
        <div className="card">
          <div className="card-t">{t("involved.pending")}</div>
          <p className="muted sm">{t("involved.pendingBody")}</p>
          <div className="d-actions" style={{ marginTop: 10 }}>
            <button className="btn" onClick={logout}>{t("involved.logout")}</button>
          </div>
        </div>
      )}

      {!me && (
        <>
          <p>{t("help.intro")}</p>
          <button type="button" className="way" onClick={onReport}>
            <b>{t("help.report")}</b>
            <span>{t("help.reportHint")}</span>
          </button>
          {/* the sign-up form is long and follows the list, so the other ways step aside */}
          {WAYS.filter((w) => way !== "review" || w === "review").map((w) => (
            <Fragment key={w}>
              <button
                type="button"
                className={`way${way === w ? " on" : ""}`}
                aria-expanded={way === w}
                onClick={(e) => {
                  setWay(way === w ? null : w)
                  // what opens below the button should be on screen
                  const el = e.currentTarget
                  requestAnimationFrame(() => el.scrollIntoView({ block: "start" }))
                }}
              >
                <b>{t(`help.${w}`)}</b>
                <span>{t(`help.${w}Hint`)}</span>
              </button>
              {way === w && w !== "review" && <OfferForm interest={w} />}
            </Fragment>
          ))}
          <p className="muted sm">{t("help.wrongEntry")}</p>
        </>
      )}

      {!me && way === "review" && (
        <form className="auth" onSubmit={submit}>
          <div className="auth-tabs">
            <button type="button" className={mode === "signup" ? "on" : ""} onClick={() => setMode("signup")}>
              {t("involved.signupBtn")}
            </button>
            <button type="button" className={mode === "signin" ? "on" : ""} onClick={() => setMode("signin")}>
              {t("involved.signinBtn")}
            </button>
          </div>
          <p className="muted sm">{mode === "signup" ? t("involved.signupBody") : t("involved.signinBody")}</p>
          {mode === "signup" && (
            <input className="field" placeholder={t("involved.name")} value={name} onChange={(e) => setName(e.target.value)} required />
          )}
          <input className="field" type="email" placeholder={t("involved.email")} value={email} onChange={(e) => setEmail(e.target.value)} required />
          <input
            className="field"
            type="password"
            placeholder={t("involved.password")}
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            minLength={8}
            required
          />
          {mode === "signin" && needCode && (
            <input
              className="field"
              inputMode="numeric"
              autoComplete="one-time-code"
              maxLength={8}
              placeholder={t("involved.code")}
              value={code}
              onChange={(e) => setCode(e.target.value)}
              autoFocus
            />
          )}
          {mode === "signup" && (
            <textarea className="field" rows={3} placeholder={t("involved.msgPh")} value={message} onChange={(e) => setMessage(e.target.value)} />
          )}
          {mode === "signup" && (
            <label className="accept">
              <input type="checkbox" checked={accept} onChange={(e) => setAccept(e.target.checked)} />
              <span>
                {t("involved.acceptPre")}{" "}
                <a href="/terms" target="_blank" rel="noreferrer">{t("involved.terms")}</a>
                {" "}{t("involved.acceptAnd")}{" "}
                <a href="/privacy" target="_blank" rel="noreferrer">{t("involved.privacy")}</a>.
              </span>
            </label>
          )}
          {mode === "signup" && <Honeypot value={hp} onChange={setHp} />}
          {mode === "signup" && <Turnstile key={widgetKey} onToken={setBotToken} />}
          {err && <p className="muted sm" style={{ color: "var(--red-text)" }}>{err}</p>}
          <button className="btn primary" type="submit" disabled={busy}>
            {busy ? "…" : mode === "signup" ? t("involved.signupBtn") : t("involved.signinBtn")}
          </button>
        </form>
      )}

      <a className="link-row" href="/guide" target="_blank" rel="noreferrer">{t("involved.guide")}</a>
      <a className="link-row" href="/awareness" target="_blank" rel="noreferrer">{t("involved.awareness")}</a>
      <a className="link-row" href="/privacy">{t("involved.privacy")}</a>
      <a className="link-row" href="/terms">{t("involved.terms")}</a>
      <a className="link-row" href="/impressum">{t("involved.impressum")}</a>
      {analyticsAvailable && (
        <p className="muted sm" style={{ marginTop: 14 }}>
          <button type="button" className="linklike" onClick={clearConsent}>{t("consent.footer")}</button>
        </p>
      )}
    </>
  )
}
