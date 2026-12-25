import { useTranslation } from "react-i18next"
import type { Report } from "./api"
import type { Review } from "./incidents"
import { UI_ICONS, iconFor } from "./category-icons"
import { LucideIcon } from "./LucideIcon"
import { isHuman } from "./review"

// Small pieces the map and the all-incidents page share.

// Palette colours are mid-tones: fine for dots, bars and glow, too dim as text
// on the dark canvas. Text in a category colour is mixed toward the text colour.
export const lift = (c: string) => `color-mix(in srgb, ${c} 55%, var(--ink))`

// Only truly empty / whitespace-only text counts as missing.
export const hasText = (s: string | null | undefined): s is string => !!s && s.trim().length > 0

// Review state, always with a text label (never colour alone). "Verified" by
// status is only shown as human verified when a person actually reviewed it.
export function ReviewBadge({ r }: { r: Pick<Report, "status" | "human_verified"> & { incident?: { review: Review } } }) {
  const { t } = useTranslation()
  if (r.incident?.review === "sources")
    return (
      <span className="rv rv-sources">
        <LucideIcon node={UI_ICONS.FileCheck} className="cat-ico sm" />
        {t("status.sources")}
      </span>
    )
  if (r.status === "verified") {
    const human = isHuman(r)
    return (
      <span className={`rv ${human ? "rv-human" : "rv-not"}`}>
        <LucideIcon node={human ? UI_ICONS.ShieldCheck : UI_ICONS.ShieldQuestionMark} className="cat-ico sm" />
        {t(human ? "status.verified" : "status.notHuman")}
      </span>
    )
  }
  return <span className="rv">{r.status === "unverified" ? t("status.unverified") : r.status}</span>
}

export function CatIcon({ k, small }: { k: string; small?: boolean }) {
  return <LucideIcon node={iconFor(k)} className={small ? "cat-ico sm" : "cat-ico"} />
}
