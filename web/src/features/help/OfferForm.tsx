import { useState, type FormEvent } from "react"
import { useTranslation } from "react-i18next"
import { api } from "../../lib/api"
import { Honeypot, Turnstile, turnstileEnabled } from "../../lib/botguard"

export type Offer = "translator" | "coder" | "organization" | "other"

/** An offer of help. It lands in the admin's list; no account is made. */
export function OfferForm({ interest }: { interest: Offer }) {
  const { t } = useTranslation()
  const [name, setName] = useState("")
  const [email, setEmail] = useState("")
  const [message, setMessage] = useState("")
  const [hp, setHp] = useState("")
  const [token, setToken] = useState<string | null>(null)
  const [widgetKey, setWidgetKey] = useState(0)
  const [state, setState] = useState<"idle" | "busy" | "sent">("idle")
  const [err, setErr] = useState("")

  const submit = async (e: FormEvent) => {
    e.preventDefault()
    if (turnstileEnabled && !token) return setErr(t("involved.botWait"))
    setState("busy")
    setErr("")
    try {
      await api.apply({ name, email, interest, message, hp_contact: hp, turnstile_token: token ?? "" })
      setState("sent")
    } catch (e2) {
      setErr(e2 instanceof Error ? e2.message : String(e2))
      setState("idle")
      setToken(null)
      setWidgetKey((k) => k + 1)
    }
  }

  if (state === "sent") return <p className="card" role="status">{t("help.sent")}</p>
  return (
    <form className="auth" onSubmit={submit}>
      <input className="field" placeholder={t("involved.name")} aria-label={t("involved.name")} value={name} onChange={(e) => setName(e.target.value)} maxLength={200} required />
      <input className="field" type="email" placeholder={t("involved.email")} aria-label={t("involved.email")} value={email} onChange={(e) => setEmail(e.target.value)} required />
      <textarea className="field" rows={3} placeholder={t("involved.msgPh")} aria-label={t("involved.msgPh")} value={message} onChange={(e) => setMessage(e.target.value)} maxLength={2000} />
      <Honeypot value={hp} onChange={setHp} />
      <Turnstile key={widgetKey} onToken={setToken} />
      {err && <p className="rm-err" role="alert">{err}</p>}
      <button className="btn primary" type="submit" disabled={state === "busy"}>{t("help.send")}</button>
    </form>
  )
}
