# dxmap — Claude Code project notes

Live at **map.nabilvs.com**. See `README.md` for what this documents and why, `PLAN.md` for design/honesty notes, `deploy/DEPLOY-DXMAP.md` for the deploy procedure in full. This file is operational knowledge for working on the codebase — read it before touching deploy, caching, or the zone-rendering system.

## Stack

FastAPI + SQLite backend (`backend/`), raw SQL, no ORM. The map and the incident pages are React 19 + Vite + TypeScript + MapLibre in `web/`; `sh web/sync-to-frontend.sh` builds them into `frontend/index.html` and `frontend/assets/`, which are committed and served by FastAPI. The other pages (`admin.html`, `guide.html`, ...) are plain HTML without a build step. `frontend/index-vanilla.html` is the old Leaflet map. Tests: `pytest tests/` (about 500), `npx vitest run` and `npx tsc -b --noEmit` in `web/`.

The sections "Zone rendering" and the `index.html` notes below describe the old vanilla map.

- `backend/app.py` — FastAPI routes
- `backend/db.py` — all SQL, schema, report lifecycle
- `backend/incidents.py`, `backend/incident_routes.py` — incidents (one entry per event), agent queue, quality gate, volunteer decisions
- `backend/auth.py` — session-cookie auth, ADMIN/VERIFIER roles
- `backend/agent.py` — the scraping agent (Bluesky/Mastodon/YouTube) that files automated leads
- `backend/lawref.py` — category definitions (`CATEGORIES` dict) + StGB statute references
- `backend/geolocate.py` — Nominatim geocoding for scraped posts
- `frontend/index.html` — the live map (biggest file, ~1500 lines, all JS inline)
- `frontend/admin.html` — moderation console
- `frontend/guide.html`, `awareness.html`, `privacy.html`, `terms.html` — static informational pages
- `frontend/i18n.js` — all UI strings, 4 locales (en/de/fr/ar) as flat key objects. Any user-facing string change needs all 4.

## Deploy — NOT git-based on the VPS

Local repo → `rsync -az --delete` (excluding `backend/dxmap.db*`, `improvements.log`, `frontend/data/`, `.env`, `__pycache__/`, `.git/`, `venv/`) → `/docker/dxmap/` on `root@187.127.69.64` (same VPS as nabilvs.com) → `ssh ... "cd /docker/dxmap && docker compose build && docker compose up -d"`. The production DB lives in a Docker named volume, mounted separately from the synced source tree — rsync never touches it. `Dockerfile` does `COPY backend/` and `COPY frontend/` at build time, so **every frontend change needs a full rebuild**, not just a container restart.

Full rsync+build+up command sequence is in `deploy/DEPLOY-DXMAP.md` — copy it exactly, don't improvise the exclude list (getting it wrong risks clobbering the live DB or config).

## Cloudflare cache gotcha

`map.nabilvs.com` is Cloudflare-proxied. `/static/*` (i18n.js, awareness-data.js) gets `max-age=14400` and edge-caches — a deploy's JS changes are invisible to visitors for up to 4h without a cache-bust. The available Cloudflare API token is read-only; there is no working purge-cache path.

**Pattern:** every HTML file that includes `/static/i18n.js` or `/static/awareness-data.js` carries a `?v=YYYYMMDDx` query string. Bump the letter suffix on every deploy that changes either file, across **all 6 files**: `index.html`, `admin.html`, `guide.html`, `awareness.html`, `privacy.html`, `terms.html`. `site.css` and `theme.js` (the shared look of the plain pages) carry the same `?v=`; bump them the same way. `frontend/index.html` is now the built app and needs no query string (its assets are hashed). A fresh version string is a new cache key (`cf-cache-status: MISS`), guaranteeing the new content is what gets served. `/` itself is `cf-cache-status: DYNAMIC` (never cached), so only the two `/static/*.js` files need this.

## Report lifecycle — read before touching visibility logic

`status`: `pending` → (moderator reviews) → `verified` | `dismissed`. Automated agent-scraped reports (real source URL) skip `pending` and publish immediately as `unverified` — still a real, unreviewed lead, distinct from a human-filed report which starts `pending`.

`db.list_reports()` (the public feed, `GET /api/reports`) excludes `dismissed` and `pending` always. It does **not** exclude `unverified` — this matters a lot in practice: as of writing, **0 of ~3,800 reports in production are `status='verified'`**. Any filter that requires `status='verified'` will show nothing. If you need to distinguish "auto-detected, not yet categorized" from "properly classified," use `category != 'far_right_mention'` (the literal catch-all category, labeled "Far-right context (needs review)") — not verification status.

Self-filed reports: anonymous, no accounts. `edit_token` returned once at submission, saved client-side in `localStorage`. `GET /api/reports/{id}?edit_token=...` is the only way a filer sees their own `pending` report again on a later visit — it's excluded from the public feed until reviewed. If you touch the submit flow, keep this path working; it's easy to silently break (it broke once already — the filer's own report was visible only for the one moment right after submitting, then gone).

**"Human verified" is its own column.** `status='verified'` also holds rows a one-time script bulk-verified (2026-09-01, no `report_history` row). Only `reports.human_verified=1` (set by `db.set_status(..., by_human=True)` from the admin set-status and Pantheon review endpoints, cleared when a report leaves `verified`) may be shown as "Human verified". Never set it from the scraper, a script or a test helper. The public API returns `human_verified: bool` on every report.

**Trust boundary for `human_verified`.** dxmap keeps no roster of reviewers and cannot tell a person from a script by itself. The boundary is the Pantheon service token (`DXMAP_SERVICE_TOKEN`, `/api/service/*`) plus the admin login. "Human" means: a person authenticated on nabilvs.com who holds the `vol-incident-review` badge, whose session identity nabilvs.com passes as `moderator` (a pseudonymous `vol_<hex>` id, never an e-mail). Whoever holds the service token can mark reports human verified; protect it like an admin password. The same applies to admin accounts (the admin console records the moderator's e-mail). The startup backfill treats `pantheon:` and e-mail editors in `report_history` as human for the same reason.

## Incidents and agents

A `reports` row is a lead (one post or one filed report); an `incidents` row is the event. The public pages show incidents. Merges are reversible (`merged_into`), nothing is deleted. Flow: researcher, investigator, a different agent as checker, quality gate, volunteer. Only a volunteer's approval publishes. Full guide: `docs/AGENTS-WORKFLOW.md`.

A report a person filed (`source='user'`) is never published in their own words: `POST /api/admin/reports/{id}/rewrite` replaces the text and removes the original from the row and `report_history`. While `rewritten_at` is NULL the row is raw: keep it away from the public, from agents and from outside services (`db.is_raw`).

The research page (`/incidents`, its list, charts and CSV) also counts collected leads without a known place (`_PUBLIC` in `incidents.py`, owner decision 2026-12-25), without their text, place name or links until someone has checked them (`unread`), because many name private people. The page lists real incidents only (`is_real`): agents judge collected posts (`incident_sorting`), one judged `not` leaves the page, and one without a place appears only once judged `real`. The map and `GET /api/reports` show only what has a point.

Locations are shown in place unless the reporter chose to blur (`_public_point` in `app.py`). This replaced the older "always blur sensitive categories" rule.

## Zone rendering (`rebuildZones()` in index.html)

Ingress-style: every point in a category joins one connected network via a minimum spanning tree (`minSpanningTree()`, O(n²) Prim's — don't revert to the naive O(n³) full-rescan version), plus one convex-hull "cloud" field per category, colored to that category's hex and CSS-animated. **Opt-in** — off by default (`zonesOn = false`), toggled via a checkbox in the map-key drawer. This was originally always-on and was the single biggest cause of map lag (continuous SVG animations across every category on every load); don't remove the toggle without re-measuring performance first.

`far_right_mention` never joins a zone (see report lifecycle note above) — every other category does, regardless of verification status.

## Categories

`CATEGORIES` in `backend/lawref.py`: 10 Germany/StGB-specific (drive `_INDICATORS` regex classification + `STATUTES`), 9 broader global (UI-only), 1 `solidarity_event` (UI-only, star icon not dot, explicitly excluded from `SENSITIVE_CATEGORIES`). Adding a category is free-text on `reports.category` — no migration needed, just add the dict entry + i18n key (`cat.<key>`) in all 4 languages.

`SENSITIVE_CATEGORIES` (`sexual_violence`, `harassment`) get a wider radius (5 km instead of 500 m) when the reporter chose to blur. The report form asks exact spot or area and preselects "area" for these two categories only; the reporter can change it, and other categories have nothing preselected.

## Local dev

```bash
./run-dev.sh   # sets DXMAP_ENV=dev + throwaway admin creds, uvicorn on :8020
```

Never test zone rendering or scale-dependent behavior against synthetic 2-3 point datasets — insert real-shaped synthetic data (multiple cities, real category mix) directly into `backend/dxmap.db` via sqlite3, and delete it after. The local dev DB is small (~800 rows); production is ~3,800. Behavior that looks fine at n=3 has broken at n=500+ before (grid-clustering bucket sizes, MST complexity).
