// Thin typed client over the FastAPI backend. Run `npm run gen:api` (backend
// up) to regenerate src/lib/api-schema.d.ts from /openapi.json and tighten
// these against it.

import { toParams, type Filters, type Incident, type IncidentFile, type Pin, type ReadyDraft, type Stats } from "./incidents"

export type ReportStatus = "pending" | "unverified" | "verified" | "dismissed" | "irrelevant"

// One "Get involved" volunteer application (backend/db.py `applications`).
export interface Application {
  id: number
  name: string
  email: string
  interest: string
  message: string | null
  status: string
  created_at: number
  user_id: number | null
  account_email: string | null
  account_role: string | null
}

// Mirrors the `reports` table (backend/db.py). `created_at` is unix seconds.
export interface Report {
  id: number
  source: string
  title: string
  body: string | null
  url: string | null
  category: string
  reason: string | null
  evidence: string | null
  law: string | null
  impact: string | null
  status: ReportStatus
  lat: number | null
  lon: number | null
  place: string | null
  located: number
  created_at: number
  occurred_at?: number
  fuzzed?: boolean
  /** A person reviewed it. Missing (older API) means false: status "verified" alone is NOT human review. */
  human_verified?: boolean
  /** Reporter or reviewer asked for the exact spot. Public map shows it only once human verified. */
  show_exact?: boolean
  /** Reviewers only: when somebody rewrote a person's report without names. Empty means their own words. */
  rewritten_at?: number | null
}

/** A person's report in a reviewer's words. */
export interface Rewrite {
  title: string
  reason: string
  evidence: string
  impact: string
}

export interface CategoryMeta {
  label: string
  color: string
}

export interface Law {
  code: string
  title: string
  summary?: string
  penalty?: string
  count: number
}

// Raw shape from /api/laws (statute dict keyed by code + per-code incident counts).
type LawRefRaw = Record<string, Record<string, string>>
export interface LawsResponse {
  laws: Law[]
  totalCited: number
}

export class ApiError extends Error {
  constructor(
    public status: number,
    message: string
  ) {
    super(message)
  }
}

async function req<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(path, {
    credentials: "include",
    headers: { "Content-Type": "application/json", ...(init?.headers ?? {}) },
    ...init,
  })
  if (!res.ok) {
    const body = (await res.json().catch(() => ({}))) as { detail?: string }
    // A refused form field comes as a list of problems.
    const why = Array.isArray(body?.detail) ? body.detail.map((d: { msg?: string }) => d.msg?.replace(/^Value error, /, "")).join(". ") : body?.detail
    throw new ApiError(res.status, why ?? res.statusText)
  }
  if (res.status === 204) return undefined as T
  return res.json() as Promise<T>
}

export interface NewReport {
  title: string
  reason: string
  evidence?: string
  law?: string
  impact?: string
  category: string
  lat: number
  lon: number
  occurred_at?: number
  show_exact?: boolean
  /** Honeypot + Turnstile (lib/botguard.tsx). */
  hp_contact?: string
  turnstile_token?: string
}

export const api = {
  reports: (params: { limit?: number; all?: boolean } = {}) =>
    req<{ reports: Report[] }>(
      "/api/reports?" +
        new URLSearchParams({
          limit: String(params.limit ?? 3000),
          ...(params.all ? { all: "true" } : {}),
        })
    ).then((d) => d.reports),

  // ---- incidents: one entry per event, with every link about it ----
  // The answer carries an ETag, so the minute poll costs nothing when nothing changed.
  incidentMap: (context: boolean) =>
    req<{ total: number; incidents: Pin[] }>(`/api/incidents/map${context ? "?context=true" : ""}`),
  incidents: (f: Filters, page: number, sort: "date" | "coverage") => {
    const p = toParams(f)
    p.set("page", String(page))
    p.set("sort", sort)
    return req<{ total: number; page: number; per_page: number; incidents: Incident[] }>(`/api/incidents?${p}`)
  },
  incidentStats: (f: Filters) => req<Stats>(`/api/incidents/stats?${toParams(f)}`),
  incident: (id: number) => req<IncidentFile>(`/api/incidents/${id}`),
  hideIncident: (id: number) => req<unknown>(`/api/admin/incidents/${id}/reject`, { method: "POST" }),
  readyDrafts: () => req<{ drafts: ReadyDraft[] }>("/api/admin/incidents/review").then((d) => d.drafts),
  decideDraft: (d: ReadyDraft, action: "approve" | "refuse" | "comment", note: string, namesOk: boolean) =>
    req<unknown>(`/api/admin/incidents/${d.incident_id}/review`, {
      method: "POST",
      body: JSON.stringify({ draft_id: d.id, action, note, names_ok: namesOk }),
    }),

  // The token goes in a header, not the URL: URLs are written to access logs.
  ownReport: (id: number, editToken: string) =>
    req<Report>(`/api/reports/${id}`, { headers: { "X-Edit-Token": editToken } }),

  reportEntry: (payload: { report_id?: number; incident_id?: number; reason: string; email: string; good_faith: boolean;
    hp_contact?: string; turnstile_token?: string }) =>
    req<{ id: number; status: string }>("/api/report-entry", { method: "POST", body: JSON.stringify(payload) }),

  createReport: (payload: NewReport) =>
    req<{ id: number; status: ReportStatus; edit_token: string }>("/api/reports", {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  editOwnReport: (id: number, editToken: string, fields: Partial<NewReport>) =>
    req<{ id: number; status: string }>(`/api/reports/${id}`, {
      method: "PATCH",
      body: JSON.stringify({ ...fields, edit_token: editToken }),
    }),

  categories: () => req<{ categories: Record<string, CategoryMeta> }>("/api/categories").then((d) => d.categories),
  laws: (locale = "en"): Promise<LawsResponse> =>
    req<{ laws: LawRefRaw; counts: Record<string, number> }>("/api/laws").then((d) => {
      const pick = (m: Record<string, string>, base: string) =>
        m[`${base}_${locale}`] ?? m[`${base}_en`] ?? m[base] ?? ""
      const laws: Law[] = Object.entries(d.laws ?? {})
        .map(([code, m]) => ({
          code,
          title: pick(m, "title") || code,
          summary: pick(m, "summary"),
          penalty: pick(m, "penalty"),
          count: d.counts?.[code] ?? 0,
        }))
        .sort((a, b) => b.count - a.count || a.code.localeCompare(b.code))
      return { laws, totalCited: Object.values(d.counts ?? {}).reduce((s, n) => s + n, 0) }
    }),
  health: () =>
    req<{ status: string; stats: Record<string, number>; sources: unknown }>("/api/health"),
  heartbeat: () => req<Record<string, unknown>>("/api/heartbeat"),

  // auth
  me: (): Promise<{ email: string; role: string; verified?: boolean } | null> =>
    req<{ email: string; role: string }>("/api/auth/me")
      .then((d) => ({ email: d.email, role: d.role }))
      .catch(() => null),
  login: (email: string, password: string, code = "") =>
    req<{ email: string; role: string }>("/api/auth/login", {
      method: "POST",
      body: JSON.stringify({ email, password, code }),
    }),
  signup: (payload: {
    name: string
    email: string
    password: string
    message?: string
    accept: boolean
    hp_contact?: string
    turnstile_token?: string
  }) =>
    req<{ email: string; role: string }>("/api/auth/signup", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  logout: () => req<unknown>("/api/auth/logout", { method: "POST" }),
  resendVerification: () => req<{ sent: boolean }>("/api/auth/verify-email/resend", { method: "POST" }),

  // admin / reviewer
  adminReports: (params: { status?: string; limit?: number; offset?: number } = {}) =>
    req<{ reports: Report[]; total: number }>(
      "/api/admin/reports?" +
        new URLSearchParams({
          limit: String(params.limit ?? 100),
          offset: String(params.offset ?? 0),
          ...(params.status ? { status: params.status } : {}),
        })
    ),
  adminApplications: () =>
    req<{ applications: Application[] }>("/api/admin/applications").then((d) => d.applications),
  approveApplication: (id: number, role: "VERIFIER" | "NONE" = "VERIFIER") =>
    req<{ id: number; user_id: number; role: string }>(`/api/admin/applications/${id}/approve`, {
      method: "POST",
      body: JSON.stringify({ role }),
    }),
  setStatus: (id: number, status: ReportStatus) =>
    req<{ id: number; status: string }>(`/api/admin/reports/${id}`, {
      method: "PATCH",
      body: JSON.stringify({ status }),
    }),

  rewriteReport: (id: number, text: Rewrite, status: "verified" | "unverified") =>
    req<{ id: number; status: string }>(`/api/admin/reports/${id}/rewrite`, {
      method: "POST",
      body: JSON.stringify({ ...text, status, no_personal_data: true }),
    }),

  /** Offers of help that are not a reviewer account: translating, code, partners. */
  apply: (body: { name: string; email: string; interest: "translator" | "coder" | "organization" | "other"; message: string; hp_contact: string; turnstile_token: string }) =>
    req<{ id: number; status: string }>("/api/apply", { method: "POST", body: JSON.stringify(body) }),
  // P1: server-side geocode proxy (replaces browser -> nominatim)
  geocode: (q: string) =>
    req<{ results: { lat: number; lon: number; label: string }[] }>(
      `/api/geocode?q=${encodeURIComponent(q)}`
    ).then((d) => d.results),
}
