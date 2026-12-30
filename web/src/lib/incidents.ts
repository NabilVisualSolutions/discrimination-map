import type { Report } from "./api"

// One event. Every post or article about it is a "lead" inside it.
export type Review = "lead" | "sources" | "human"
/** Where the date comes from: a checked source, the report itself, or only the day we collected the post. */
export type DateBasis = "checked" | "stated" | "collected"

export interface Pin {
  id: number
  report_id: number | null
  title: string
  category: string
  law: string | null
  place: string | null
  lat: number | null
  lon: number | null
  date: string
  date_basis: DateBasis
  ts: number
  created_at: number
  review: Review
  n_leads: number
  n_sources: number
  has_report: boolean
  /** One person's report, read by a volunteer, with no other source. */
  account?: boolean
  town_centre: boolean
  area_only?: boolean
  /** collected without a place and read by nobody: the text stays hidden */
  unread?: boolean
  fuzzed?: boolean
}

export interface Incident extends Pin {
  categories: string[]
  country: string | null
  lead_sources: Record<string, number>
}

export interface Lead {
  id: number
  source: string
  source_name: string | null
  title: string
  url: string | null
  law: string | null
  created_at: number
  body?: string | null
  reason?: string | null
  evidence?: string | null
  impact?: string | null
}

export interface Source {
  url: string
  publisher: string | null
  title: string | null
  published_on: string | null
  supports: string | null
}

export interface NvsReport {
  summary: string
  targeted: string
  outcome: string
  unknowns: string[] | null
}

export interface IncidentFile extends Incident {
  nvs_report: NvsReport | null
  checked_at: number | null
  sources: Source[]
  /** other pages the web research found about it */
  mentions: Source[]
  leads: Lead[]
}

export interface Stats {
  total: number
  all_total: number
  /** incidents without a known place: here, but not on the map */
  unplaced: number
  leads: number
  countries: string[]
  by_day: Record<string, number>
  by_category: Record<string, number>
  by_country: Record<string, number>
  by_place: Record<string, number>
  by_review: Partial<Record<Review, number>>
  by_source: Record<string, number>
  by_date_basis: Partial<Record<DateBasis, number>>
  category_by_day: Record<string, Record<string, number>>
}

/** An investigated incident waiting for a volunteer's decision. */
export interface ReadyDraft {
  id: number
  incident_id: number
  /** true: the incident is public already and this replaces its report */
  live: boolean
  payload: NvsReport & {
    title: string
    occurred_on: string
    place: string
    category: string
    serious: boolean
    private_place: boolean
    sources: Source[]
  }
  research: {
    searches: string[]
    findings: { url: string; publisher: string; title: string; says: string; same_incident: boolean }[]
    disagreements: string[]
    not_found: string[]
  } | null
  checks: { verdict: string; notes: string }[]
  comments: { text: string; at: number }[]
}

export interface Filters {
  q: string
  category: string
  country: string
  review: "" | Review
  date_from: string
  date_to: string
  context: boolean
  placed: "" | "yes" | "no"
}
export const NO_FILTERS: Filters = { q: "", category: "", country: "", review: "", date_from: "", date_to: "", context: false, placed: "" }

/** Only what is set goes into the address, so a shared link stays short. */
export function toParams(f: Filters): URLSearchParams {
  const p = new URLSearchParams()
  for (const [k, v] of Object.entries(f)) if (v) p.set(k, String(v))
  return p
}
export function fromParams(p: URLSearchParams): Filters {
  const day = (k: string) => (/^\d{4}(-\d{2}){0,2}$/.test(p.get(k) ?? "") ? p.get(k)! : "")
  const review = p.get("review") ?? ""
  const placed = p.get("placed") ?? ""
  return {
    q: (p.get("q") ?? "").slice(0, 120),
    category: (p.get("category") ?? "").slice(0, 60),
    country: /^[A-Za-z]{2}$/.test(p.get("country") ?? "") ? p.get("country")!.toUpperCase() : "",
    review: ["lead", "sources", "human"].includes(review) ? (review as Review) : "",
    date_from: day("date_from"),
    date_to: day("date_to"),
    context: p.get("context") === "true",
    placed: placed === "yes" || placed === "no" ? placed : "",
  }
}

/** The map, list and ticker were written for reports. A pin is one incident in that shape. */
export type MapEntry = Report & { incident: Pin }
export const toEntry = (x: Pin): MapEntry => ({
  id: x.id,
  source: "",
  title: x.title,
  body: null,
  url: null,
  category: x.category,
  reason: null,
  evidence: null,
  law: x.law,
  impact: null,
  status: x.review === "human" ? "verified" : "unverified",
  human_verified: x.review === "human",
  lat: x.lat,
  lon: x.lon,
  place: x.place,
  located: x.lat == null ? 0 : 1,
  created_at: x.created_at,
  occurred_at: x.ts,
  fuzzed: x.fuzzed,
  incident: x,
})

export type Bin = "day" | "week" | "month"

/** Day, week or month: whichever keeps a chart between about 10 and 60 columns. */
export function binFor(days: string[]): Bin {
  if (days.length === 0) return "day"
  const span = (Date.parse(days[days.length - 1]) - Date.parse(days[0])) / 86_400_000
  return span <= 45 ? "day" : span <= 300 ? "week" : "month"
}
export function binStart(day: string, bin: Bin): string {
  if (bin === "day") return day
  if (bin === "month") return day.slice(0, 7) + "-01"
  const d = new Date(day + "T00:00:00Z")
  d.setUTCDate(d.getUTCDate() - ((d.getUTCDay() + 6) % 7)) // back to Monday
  return d.toISOString().slice(0, 10)
}
function nextBin(start: string, bin: Bin): string {
  const d = new Date(start + "T00:00:00Z")
  if (bin === "month") d.setUTCMonth(d.getUTCMonth() + 1)
  else d.setUTCDate(d.getUTCDate() + (bin === "week" ? 7 : 1))
  return d.toISOString().slice(0, 10)
}
/** Every bin from the first to the last day, empty ones included, so a gap in time looks like a gap. */
export function binAxis(days: string[], bin: Bin): string[] {
  if (days.length === 0) return []
  const last = binStart(days[days.length - 1], bin)
  const out: string[] = []
  for (let b = binStart(days[0], bin); b <= last && out.length < 2000; b = nextBin(b, bin)) out.push(b)
  return out
}
export function sumBins(byDay: Record<string, number>, bin: Bin): Record<string, number> {
  const out: Record<string, number> = {}
  for (const [d, n] of Object.entries(byDay)) out[binStart(d, bin)] = (out[binStart(d, bin)] ?? 0) + n
  return out
}

/** A round number at or above the maximum, for the top of an axis. */
export function niceMax(n: number): number {
  if (n <= 4) return 4
  const p = 10 ** Math.floor(Math.log10(n))
  return (p >= 100 ? [1, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10] : [1, 2, 4, 6, 8, 10]).map((m) => m * p).find((m) => m >= n) ?? 10 * p
}
