import { useState } from "react"
import { useTranslation } from "react-i18next"
import { LOCALES, applyLocale, type Locale } from "../../i18n"
import type { Theme } from "../../lib/theme"

export type Tab = "map" | "list" | "learn" | "help"
const TABS: Tab[] = ["map", "list", "learn", "help"]
const NAMES: Record<Locale, string> = { en: "English", de: "Deutsch", fr: "Français", ar: "العربية" }

const ICONS: Record<Tab, string> = {
  map: "M9 4L3 6.5v13.5l6-2.5 6 2.5 6-2.5V4l-6 2.5zM9 4v13.5M15 6.5V20",
  list: "M8 6h13M8 12h13M8 18h13M3.5 6h.01M3.5 12h.01M3.5 18h.01",
  learn: "M4 5a2 2 0 012-2h13v16H6a2 2 0 00-2 2zM4 19a2 2 0 012-2h13",
  help: "M12 20s-7.5-4.6-7.5-10.2A4.3 4.3 0 0112 7.200a4.3 4.3 0 017.5 2.600C19.500 15.400 12 20 12 20z",
}

export const Icon = ({ d }: { d: string }) => (
  <svg viewBox="0 0 24 24" width={22} height={22} fill="none" stroke="currentColor" strokeWidth={1.8} strokeLinecap="round" strokeLinejoin="round" aria-hidden>
    <path d={d} />
  </svg>
)

/** Main sections. In the header on a wide screen, at the bottom on a phone. */
export function Nav({ tab, onTab, className, badge }: { tab: Tab; onTab: (t: Tab) => void; className: string; badge?: number }) {
  const { t } = useTranslation()
  return (
    <nav className={className} aria-label={t("nav.label")}>
      {TABS.map((v) => (
        <button key={v} type="button" aria-current={tab === v ? "page" : undefined} className={`nav-b nav-${v}`} onClick={() => onTab(v)}>
          <Icon d={ICONS[v]} />
          <span>{t(`nav.${v}`)}</span>
          {v === "help" && !!badge && <b className="nav-badge">{badge}</b>}
        </button>
      ))}
    </nav>
  )
}

export function Header({
  tab,
  onTab,
  theme,
  onTheme,
  onReport,
  badge,
}: {
  tab: Tab
  onTab: (t: Tab) => void
  theme: Theme
  onTheme: () => void
  onReport: () => void
  badge?: number
}) {
  const { t, i18n } = useTranslation()
  const [open, setOpen] = useState(false)
  return (
    <header className="topbar">
      <p className="brand">{t("app.name")}</p>
      <Nav tab={tab} onTab={onTab} className="nav-top" badge={badge} />
      <span className="grow" />
      <a className="tb-link" href="/incidents">{t("nav.research")}</a>
      <button type="button" className="tb-btn" onClick={onTheme} aria-label={t(theme === "dark" ? "theme.toLight" : "theme.toDark")} title={t(theme === "dark" ? "theme.toLight" : "theme.toDark")}>
        <Icon d={theme === "dark" ? "M12 8a4 4 0 100 8 4 4 0 000-8zM12 2v2M12 20v2M2 12h2M20 12h2M5 5l1.5 1.5M17.5 17.5L19 19M19 5l-1.5 1.5M6.5 17.5L5 19" : "M20 14.500A8 8 0 019.500 4a8 8 0 1010.5 10.500z"} />
      </button>
      <div className="lang">
        <button type="button" className="tb-btn" onClick={() => setOpen((v) => !v)} aria-label={t("lang.label")} aria-expanded={open}>
          <span className="lang-long">{NAMES[i18n.language as Locale] ?? i18n.language}</span>
          <span className="lang-short">{i18n.language.toUpperCase()}</span>
        </button>
        {open && (
          <div className="lang-menu">
            {LOCALES.map((l) => (
              <button
                key={l}
                type="button"
                lang={l}
                className={l === i18n.language ? "on" : ""}
                onClick={() => {
                  applyLocale(l)
                  setOpen(false)
                }}
              >
                {NAMES[l]}
              </button>
            ))}
          </div>
        )}
      </div>
      <button type="button" className="btn-report tb-report" onClick={onReport}>{t("report.button")}</button>
    </header>
  )
}
