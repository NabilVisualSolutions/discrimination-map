import { isHuman } from "./review"
import type { MapEntry } from "./incidents"
import type { Report } from "./api"

/**
 * How sure we are, in three steps. The map draws it as the fill of the mark:
 * filled = checked, solid outline = one person's account, dashed = not checked.
 */
export const CERTAINTIES = ["checked", "account", "lead"] as const
export type Certainty = (typeof CERTAINTIES)[number]

export function certaintyOf(r: MapEntry | Report): Certainty {
  if ("incident" in r) {
    if (r.incident.account) return "account"
    return r.incident.review === "lead" ? "lead" : "checked"
  }
  return isHuman(r) ? "checked" : "lead"
}

/**
 * The date as we really know it. For collected posts it is only the day the
 * post was found, and the text says so.
 */
export function whenText(r: MapEntry, lang: string, t: (key: string, o?: Record<string, unknown>) => string): string {
  const date = new Date((r.occurred_at ?? r.created_at) * 1000).toLocaleDateString(lang, { dateStyle: "medium" })
  return r.incident.date_basis === "collected" ? t("date.collected", { date }) : date
}
