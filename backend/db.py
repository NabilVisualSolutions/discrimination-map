"""
Persistence layer for Discrimination Map.

Uses SQLite in WAL mode: zero-config, genuinely persistent on disk, and safe
for the concurrent reads (API) + writes (agent) this app does. Swap the
connection factory for Postgres later without touching the API surface.
"""
from __future__ import annotations

import html
import hashlib
import hmac
import json
import math
import os
import secrets
import sqlite3
import time
from contextlib import contextmanager
from typing import Any, Iterator, Optional

import secretbox

# DB lives next to the app data, NOT under any web-served directory.
DB_PATH = os.environ.get("DXMAP_DB_PATH", os.path.join(os.path.dirname(__file__), "dxmap.db"))

_SCHEMA = """
CREATE TABLE IF NOT EXISTS reports (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    source       TEXT    NOT NULL,          -- 'bluesky', 'mastodon', 'user', ...
    external_id  TEXT,                       -- source's own id, for dedupe
    title        TEXT    NOT NULL,
    body         TEXT,
    url          TEXT,
    category     TEXT    DEFAULT 'general',
    -- Documentation fields (the four asked-for annotations):
    reason       TEXT,                       -- why this is flagged (alleged)
    evidence     TEXT,                       -- the proof: source text / link
    law          TEXT,                       -- possibly-applicable statute code
    impact       TEXT,                       -- harm / "terror" described
    verified     INTEGER NOT NULL DEFAULT 0, -- 1 once a human confirms it
    status       TEXT    NOT NULL DEFAULT 'unverified', -- pending|unverified|verified|dismissed
    lat          REAL,
    lon          REAL,
    place        TEXT,                       -- resolved place name, if any
    located      INTEGER NOT NULL DEFAULT 0, -- 1 if lat/lon are set
    created_at   INTEGER NOT NULL,           -- unix seconds
    UNIQUE(source, external_id)
);
CREATE INDEX IF NOT EXISTS idx_reports_created ON reports(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_reports_located ON reports(located);
CREATE INDEX IF NOT EXISTS idx_reports_url ON reports(url);

CREATE TABLE IF NOT EXISTS heartbeats (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    ran_at      INTEGER NOT NULL,
    source      TEXT    NOT NULL,
    ok          INTEGER NOT NULL,
    found       INTEGER NOT NULL DEFAULT 0,
    latency_ms  INTEGER,
    detail      TEXT
);
CREATE INDEX IF NOT EXISTS idx_heartbeats_ran ON heartbeats(ran_at DESC);

-- Server-side secrets that must survive restarts (the report-blur key). Never
-- selected by any API route.
CREATE TABLE IF NOT EXISTS app_secrets (
    name  TEXT PRIMARY KEY,
    value BLOB NOT NULL
);

-- Three roles: NONE (self-registered via email/Google, no permissions until
-- an ADMIN promotes them — this is the "only I can assign reviewers" gate),
-- VERIFIER (can verify/dismiss reports), ADMIN (full control, incl. user
-- management + hard delete). No CHECK constraint here on purpose — role
-- validity is enforced in Python (see create_user/update_user_role) so
-- adding a role later never needs a table-rebuild migration again.
CREATE TABLE IF NOT EXISTS users (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    email         TEXT    NOT NULL UNIQUE,
    password_hash TEXT    NOT NULL,
    role          TEXT    NOT NULL DEFAULT 'NONE',
    provider      TEXT    NOT NULL DEFAULT 'email',  -- 'email' | 'google'
    created_at    INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS email_tokens (
    token_hash TEXT PRIMARY KEY,
    user_id    INTEGER NOT NULL,
    expires_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS sessions (
    token       TEXT    PRIMARY KEY,
    user_id     INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    expires_at  INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_sessions_expires ON sessions(expires_at);

-- Volunteer / translator / coder / organization-partner applications from
-- the public "Get involved" tab. Reviewed by ADMIN/VERIFIER from the admin
-- panel; not tied to a user account (applicants aren't required to sign up).
CREATE TABLE IF NOT EXISTS applications (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT    NOT NULL,
    email       TEXT    NOT NULL,
    interest    TEXT    NOT NULL,   -- volunteer | translator | coder | organization | other
    message     TEXT,
    status      TEXT    NOT NULL DEFAULT 'new',  -- new | contacted | closed
    created_at  INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_applications_created ON applications(created_at DESC);

-- Append-only audit trail for report edits. One row per CHANGED field per
-- edit call (a single PATCH touching 3 fields writes 3 rows), so a
-- moderator can see exactly what changed, when, and by whom — without
-- changing who is allowed to edit what (self-edit/moderator-edit rules are
-- unchanged, this only adds a record of what happened).
CREATE TABLE IF NOT EXISTS report_history (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    report_id   INTEGER NOT NULL REFERENCES reports(id) ON DELETE CASCADE,
    edited_by   TEXT    NOT NULL,   -- 'self' (edit_token holder) or a moderator's email
    field       TEXT    NOT NULL,
    old_value   TEXT,
    new_value   TEXT,
    edited_at   INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_report_history_report ON report_history(report_id, edited_at DESC);

-- What remains after a report is hard-deleted. report_history cascades away with
-- its report, so without this a deletion left no trace at all. Deliberately NO
-- content: not the title, text, evidence or old/new field values, because a
-- deletion is often a takedown or a privacy request. Only who, when, what kind,
-- and which fields had been edited by whom.
-- Sensitive account actions (resetting someone's two-step sign-in, ...).
CREATE TABLE IF NOT EXISTS admin_actions (
    id     INTEGER PRIMARY KEY AUTOINCREMENT,
    actor  TEXT NOT NULL,
    action TEXT NOT NULL,
    target TEXT NOT NULL,
    at     INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS report_deletions (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    report_id   INTEGER NOT NULL,
    source      TEXT,
    category    TEXT,
    status      TEXT,
    deleted_by  TEXT NOT NULL,
    deleted_at  INTEGER NOT NULL,
    history     TEXT     -- JSON [{field, edited_by, edited_at}], no values
);
"""

# Additive migrations for columns added after the initial CREATE TABLE, so
# `init_db()` stays safe to run against an already-populated production DB
# (SQLite's ADD COLUMN is a fast metadata-only change, no table rewrite).
_MIGRATIONS: list[tuple[str, str]] = [
    ("reports", "ALTER TABLE reports ADD COLUMN status TEXT NOT NULL DEFAULT 'unverified'"),
    ("reports", "ALTER TABLE reports ADD COLUMN edit_token TEXT"),
    # Links a "Get involved" application to the account created at signup, so
    # an ADMIN can promote the applicant to VERIFIER in one click.
    ("applications", "ALTER TABLE applications ADD COLUMN user_id INTEGER"),
    # When the incident actually happened, as opposed to when it was filed
    # (`created_at`). Lets people report past events; the map timeline and
    # filters read this. Backfilled to created_at for every existing row.
    ("reports", "ALTER TABLE reports ADD COLUMN occurred_at INTEGER"),
    # Records that a self-registered volunteer accepted the Terms + Privacy
    # Policy at signup (unix seconds).
    ("users", "ALTER TABLE users ADD COLUMN accepted_terms_at INTEGER"),
    # Set when the person clicks the link mailed to them at sign-up. Accounts
    # older than the feature are treated as verified (backfill below).
    ("users", "ALTER TABLE users ADD COLUMN email_verified_at INTEGER"),
    # How the session was opened: 'password' or 'google'. Google sign-in counts
    # as the second factor for ADMIN (the Google account's own 2-step applies).
    ("sessions", "ALTER TABLE sessions ADD COLUMN via TEXT NOT NULL DEFAULT 'password'"),
    # Two-step sign-in (authenticator app, RFC 6238). The secret is only
    # trusted once totp_enabled=1; totp_last_step stops a code being reused.
    ("users", "ALTER TABLE users ADD COLUMN totp_secret TEXT"),
    ("users", "ALTER TABLE users ADD COLUMN totp_enabled INTEGER NOT NULL DEFAULT 0"),
    ("users", "ALTER TABLE users ADD COLUMN totp_last_step INTEGER NOT NULL DEFAULT 0"),
    # "Human verified" must be literally true. `status='verified'` also holds
    # rows a one-time script bulk-verified, so the label cannot hang off it.
    # human_verified is set ONLY by the moderator paths (set_status with
    # by_human=True) and cleared when a report leaves 'verified'. No column
    # stores WHICH person: that stays in report_history, as before.
    ("reports", "ALTER TABLE reports ADD COLUMN human_verified INTEGER NOT NULL DEFAULT 0"),
    ("reports", "ALTER TABLE reports ADD COLUMN human_verified_at INTEGER"),
    # Publisher name for items that come from a named outlet (RSS/Atom feeds):
    # shown as attribution next to the headline and the link to the original.
    ("reports", "ALTER TABLE reports ADD COLUMN source_name TEXT"),
    # Reporter's request to show the exact spot instead of the public blur.
    # Takes effect only once a person has verified the report (human_verified)
    # and a reviewer can switch it either way. Default 0: blurred.
    ("reports", "ALTER TABLE reports ADD COLUMN show_exact INTEGER NOT NULL DEFAULT 0"),
    # The link without scheme, www or tracking tags. UNIQUE (index below), so
    # the database itself refuses the same page twice.
    ("reports", "ALTER TABLE reports ADD COLUMN url_key TEXT"),
    # When a volunteer or admin rewrote a person's report without names or
    # personal data. NULL on a report from a person means: their own words, for
    # reviewers' eyes only, never for the map, an agent or an outside service.
    ("reports", "ALTER TABLE reports ADD COLUMN rewritten_at INTEGER"),
]

# How a report_history row counts as a human decision. edited_by is 'self'
# (anonymous edit-token holder), 'unknown' (the set_status default, i.e. a
# script or test), a moderator's e-mail (admin console), or 'pantheon:<id>'
# (volunteer review relayed by nabilvs.com). Only the last two are human:
# an '@' in the value, or the 'pantheon:' prefix. 'self' and 'unknown' never are.
_HUMAN_EDITOR_SQL = "(h.edited_by LIKE 'pantheon:%' OR h.edited_by LIKE '%@%')"

_BACKFILL_HUMAN_VERIFIED = f"""
UPDATE reports SET
    human_verified = 1,
    human_verified_at = (
        SELECT h.edited_at FROM report_history h
        WHERE h.report_id = reports.id AND h.field = 'status'
        ORDER BY h.edited_at DESC, h.id DESC LIMIT 1)
WHERE status = 'verified' AND human_verified = 0 AND EXISTS (
    SELECT 1 FROM report_history h
    WHERE h.id = (
        SELECT h2.id FROM report_history h2
        WHERE h2.report_id = reports.id AND h2.field = 'status'
        ORDER BY h2.edited_at DESC, h2.id DESC LIMIT 1)
      AND h.new_value = 'verified' AND {_HUMAN_EDITOR_SQL})
"""


def _run_migrations(conn: sqlite3.Connection) -> None:
    # The users-table rebuild goes FIRST: it recreates the table, so any column
    # the ALTER loop below had already added would be dropped by it (this
    # silently lost the two-step columns, and accepted_terms_at before them).
    _migrate_users_table(conn)
    for table, ddl in _MIGRATIONS:
        col = ddl.split("ADD COLUMN")[1].strip().split()[0]
        existing = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
        if col not in existing:
            conn.execute(ddl)
    # Accounts that existed before email verification were vouched for by an
    # admin or came in another way: do not lock them out.
    conn.execute(
        "UPDATE users SET email_verified_at = created_at"
        " WHERE email_verified_at IS NULL AND created_at < 1792529911"
    )
    # Backfill human_verified from report_history on EVERY start. The ALTER
    # above autocommits on its own, so a crash between it and this UPDATE would
    # leave the column without its backfill; running it each time heals that.
    # It is idempotent and cannot invent a flag: it only touches rows that are
    # still 'verified', still 0, and whose LATEST status change is a human move
    # to 'verified' (see _HUMAN_EDITOR_SQL). Rows verified without any history
    # (the 2026-09-01 bulk script) never match. A flag cleared by leaving
    # 'verified' is not resurrected, because the latest history row then says so.
    conn.execute(_BACKFILL_HUMAN_VERIFIED)
    # Backfill status from the legacy `verified` flag for rows written before
    # `status` existed (verified=1 -> 'verified', everything else stays as
    # the column default, 'unverified').
    conn.execute(
        "UPDATE reports SET status = 'verified' WHERE verified = 1 AND status = 'unverified'"
    )
    # Backfill edit_token for pre-existing rows written before that column
    # existed — each gets its own random token so old reports become
    # editable too (nobody has it yet, but a future export/lookup could).
    for row in conn.execute("SELECT id FROM reports WHERE edit_token IS NULL").fetchall():
        conn.execute(
            "UPDATE reports SET edit_token = ? WHERE id = ?",
            (secrets.token_urlsafe(16), row["id"]),
        )
    # Backfill occurred_at = created_at for rows written before that column
    # existed (and for any scraped row that never sets it explicitly).
    conn.execute("UPDATE reports SET occurred_at = created_at WHERE occurred_at IS NULL")
    # Deferred until here because the column above may not exist until the
    # ALTER TABLE loop just ran.
    conn.execute("CREATE INDEX IF NOT EXISTS idx_reports_status ON reports(status)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_reports_occurred ON reports(occurred_at)")
    _backfill_url_keys(conn)
    # Sessions from before the cookie value was hashed hold raw tokens that can
    # never match again (lookups hash the cookie): remove them. A real hash is
    # always 64 hex characters.
    conn.execute("DELETE FROM sessions WHERE length(token) != 64")


def _backfill_url_keys(conn: sqlite3.Connection) -> None:
    """Fill url_key for rows written before it existed. Where two old rows share
    a page the oldest keeps the key and the others stay NULL: nothing is deleted."""
    from rssfeeds import url_key
    rows = conn.execute("SELECT id, url FROM reports WHERE url_key IS NULL AND url IS NOT NULL ORDER BY id").fetchall()
    if rows:
        taken = {r["url_key"] for r in conn.execute("SELECT url_key FROM reports WHERE url_key IS NOT NULL")}
        fill = []
        for r in rows:
            key = url_key(r["url"])
            if key not in taken:
                taken.add(key)
                fill.append((key, r["id"]))
        conn.executemany("UPDATE reports SET url_key = ? WHERE id = ?", fill)
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_reports_url_key ON reports(url_key)")


def _migrate_users_table(conn: sqlite3.Connection) -> None:
    """
    Two changes needed on a `users` table created before self-registration
    existed: add the `provider` column, and drop the old
    `CHECK(role IN ('ADMIN','VERIFIER'))` constraint so a self-registered
    'NONE' role can be inserted. SQLite has no ALTER TABLE DROP CONSTRAINT,
    so the CHECK removal rebuilds the table — `id` values are preserved
    exactly, so `sessions.user_id` stays logically valid.

    Gotcha (hit in production once): by default SQLite's `ALTER TABLE
    RENAME` rewrites *every other table's* FOREIGN KEY clauses that
    reference the renamed table, so `sessions`'s `REFERENCES users(id)`
    silently became `REFERENCES users_old_check(id)` — then that table got
    dropped, leaving every session-creating query failing with "no such
    table: users_old_check". `PRAGMA legacy_alter_table=ON` disables that
    rewrite for the duration of the rename.
    """
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(users)").fetchall()}
    if "provider" not in cols:
        conn.execute("ALTER TABLE users ADD COLUMN provider TEXT NOT NULL DEFAULT 'email'")

    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='users'"
    ).fetchone()
    if row and row["sql"] and "CHECK" in row["sql"]:
        conn.execute("PRAGMA foreign_keys=OFF")
        conn.execute("PRAGMA legacy_alter_table=ON")
        conn.execute("ALTER TABLE users RENAME TO users_old_check")
        conn.execute("""
            CREATE TABLE users (
                id            INTEGER PRIMARY KEY AUTOINCREMENT,
                email         TEXT    NOT NULL UNIQUE,
                password_hash TEXT    NOT NULL,
                role          TEXT    NOT NULL DEFAULT 'NONE',
                provider      TEXT    NOT NULL DEFAULT 'email',
                created_at    INTEGER NOT NULL,
                accepted_terms_at INTEGER,
                totp_secret   TEXT,
                totp_enabled  INTEGER NOT NULL DEFAULT 0,
                totp_last_step INTEGER NOT NULL DEFAULT 0
            )
        """)
        # Copy every column both tables have, so nothing the old table held is lost.
        old_cols = {r["name"] for r in conn.execute("PRAGMA table_info(users_old_check)").fetchall()}
        new_cols = [r["name"] for r in conn.execute("PRAGMA table_info(users)").fetchall()]
        shared = ", ".join(c for c in new_cols if c in old_cols)
        conn.execute(f"INSERT INTO users ({shared}) SELECT {shared} FROM users_old_check")
        conn.execute("DROP TABLE users_old_check")
        conn.execute("PRAGMA legacy_alter_table=OFF")
        conn.execute("PRAGMA foreign_keys=ON")

    # One-time repair for databases that already hit the bug above (the
    # sessions table's FK clause got rewritten to point at the
    # now-nonexistent `users_old_check`, even though `sessions` itself has
    # no CHECK constraint to trigger the branch above).
    srow = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='sessions'"
    ).fetchone()
    if srow and srow["sql"] and "users_old_check" in srow["sql"]:
        # Mid-transaction PRAGMA foreign_keys toggles are a no-op in SQLite,
        # so DELETE/DROP against the broken table can still trip FK
        # resolution. RENAME is pure metadata (no row/FK validation), so
        # it works regardless — same trick as the users-table fix above.
        conn.execute("PRAGMA legacy_alter_table=ON")
        conn.execute("ALTER TABLE sessions RENAME TO sessions_broken_fk")
        conn.execute("""
            CREATE TABLE sessions (
                token       TEXT    PRIMARY KEY,
                user_id     INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                expires_at  INTEGER NOT NULL
            )
        """)
        conn.execute("""
            INSERT INTO sessions (token, user_id, expires_at)
            SELECT token, user_id, expires_at FROM sessions_broken_fk
        """)
        conn.execute("DROP TABLE sessions_broken_fk")
        conn.execute("PRAGMA legacy_alter_table=OFF")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_sessions_expires ON sessions(expires_at)")


@contextmanager
def _conn() -> Iterator[sqlite3.Connection]:
    """Yield a connection with sane pragmas and row access by name."""
    conn = sqlite3.connect(DB_PATH, timeout=10)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db() -> None:
    """Create tables/indexes if they do not exist. Safe to call repeatedly."""
    with _conn() as conn:
        conn.executescript(_SCHEMA)
        _run_migrations(conn)
    import incidents  # local import: incidents imports db
    incidents.init()


def insert_report(
    *,
    source: str,
    title: str,
    body: Optional[str] = None,
    url: Optional[str] = None,
    category: str = "general",
    external_id: Optional[str] = None,
    reason: Optional[str] = None,
    evidence: Optional[str] = None,
    law: Optional[str] = None,
    impact: Optional[str] = None,
    status: Optional[str] = None,
    lat: Optional[float] = None,
    lon: Optional[float] = None,
    place: Optional[str] = None,
    created_at: Optional[int] = None,
    occurred_at: Optional[int] = None,
    source_name: Optional[str] = None,
    show_exact: bool = False,
) -> Optional[int]:
    """
    Insert a report. Returns the new row id, or None if it was a duplicate
    (same source + external_id, OR same url — the latter catches the same
    post getting federated across Mastodon instances under different
    instance-local external_ids, which the UNIQUE constraint alone misses).
    Never raises on duplicates.

    `status` defaults per the evidence policy: a report with a real `url`
    (always true for agent-scraped posts, since they cite a public source)
    stays 'unverified' — visible immediately, fuzzed, labeled as an
    automated lead. A report with no `url` (every user submission today —
    the free-text `evidence` field isn't a verifiable source) defaults to
    'pending' — held out of the public feed until an ADMIN/VERIFIER reviews
    it, because an anonymous unverifiable claim shouldn't publish itself.

    `created_at` allows tests (or future imports) to set a specific timestamp.
    Defaults to current time if not provided.
    """
    located = 1 if (lat is not None and lon is not None) else 0
    normalized_url = url.strip().rstrip("/") if url else None
    if source != "user":
        # Feeds and APIs hand us HTML-escaped text (&quot; &amp; &#39;). Store
        # it decoded: the UI escapes on output. A person's own words stay as typed.
        title = html.unescape(title) if title else title
        body = html.unescape(body) if body else body
        reason = html.unescape(reason) if reason else reason
    # Only web links are ever stored as a source: a javascript:, data: or
    # protocol-relative URL here would become a clickable link in the UI.
    if normalized_url and not normalized_url.lower().startswith(("http://", "https://")):
        return None
    from rssfeeds import url_key as _url_key  # local import: rssfeeds has no db dependency
    key = _url_key(normalized_url) if normalized_url else None
    if status is None:
        status = "unverified" if normalized_url else "pending"
    ts = created_at if created_at is not None else int(time.time())
    occ = occurred_at if occurred_at is not None else ts
    try:
        with _conn() as conn:
            if normalized_url:
                existing = conn.execute(
                    "SELECT id FROM reports WHERE url = ? OR url_key = ? LIMIT 1", (normalized_url, key)
                ).fetchone()
                if existing is not None:
                    return None
            cur = conn.execute(
                """
                INSERT INTO reports
                    (source, external_id, title, body, url, category,
                     reason, evidence, law, impact, verified, status,
                     lat, lon, place, located, created_at, occurred_at, edit_token,
                     source_name, show_exact, url_key)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (source, external_id, title, body, normalized_url, category,
                 reason, evidence, law, impact, 1 if status == "verified" else 0, status,
                 lat, lon, place, located, ts, occ, secrets.token_urlsafe(16),
                 source_name, 1 if show_exact else 0, key),
            )
            return cur.lastrowid
    except sqlite3.IntegrityError:
        # UNIQUE(source, external_id) or url_key collision -> already have it.
        return None


def known_urls_and_titles() -> tuple[list[str], list[str]]:
    """Every stored URL and title, for de-duplicating a feed against the map."""
    with _conn() as conn:
        rows = conn.execute("SELECT url, title FROM reports").fetchall()
    return [r["url"] for r in rows if r["url"]], [r["title"] for r in rows if r["title"]]


def known_for_dedupe() -> list[dict[str, Any]]:
    """Every stored report's url, title, time, place and status, for feed de-duplication."""
    with _conn() as conn:
        rows = conn.execute(
            "SELECT url, title, status, place, COALESCE(occurred_at, created_at) AS ts FROM reports"
        ).fetchall()
    return [dict(r) for r in rows]


def set_location(report_id: int, lat: float, lon: float, place: str) -> None:
    """Attach coordinates to a previously-unlocated report."""
    with _conn() as conn:
        conn.execute(
            "UPDATE reports SET lat=?, lon=?, place=?, located=1 WHERE id=?",
            (lat, lon, place, report_id))


def list_reports(
    limit: int = 500, located_only: bool = True, as_of: int | None = None,
    viewer_is_reviewer: bool = False,
) -> list[dict[str, Any]]:
    """
    Return recent reports as plain dicts, newest first.

    Public feed (`viewer_is_reviewer=False`): open automated leads
    ('unverified') and human-verified reports. People-filed reports wait
    ('pending') until a volunteer or admin has reviewed them.

    Reviewer feed (`viewer_is_reviewer=True`, i.e. VERIFIER/ADMIN): every
    report except the ones already judged out (`dismissed`, `irrelevant`),
    so the review queue and the reviewer's map show the backlog too.

    Optional `as_of` (unix timestamp): only return reports with
    created_at <= as_of. Enables server-side timeline filtering.
    """
    if viewer_is_reviewer:
        q = "SELECT * FROM reports WHERE status NOT IN ('dismissed', 'irrelevant')"
    else:
        # Public map (owner decision 2026-11-15): every automated lead that
        # is still open ('unverified') plus what a person verified. Checked
        # and unchecked rows are told apart in the UI by `human_verified`.
        # A script-set 'verified' without a person stays off, and so do
        # people-filed reports waiting for review ('pending'), dismissed and
        # irrelevant rows.
        q = ("SELECT * FROM reports WHERE (status = 'unverified'"
             " OR (status = 'verified' AND human_verified = 1))"
             # An incident the quality gate hid takes its reports along, those
             # of entries merged into it included. `restore` brings them back.
             " AND (incident_id IS NULL OR incident_id NOT IN (WITH RECURSIVE hidden(id) AS ("
             "SELECT id FROM incidents WHERE review = 'rejected' AND merged_into IS NULL"
             " UNION SELECT i.id FROM incidents i JOIN hidden h ON i.merged_into = h.id)"
             " SELECT id FROM hidden))")
    params: list[Any] = []
    if located_only:
        q += " AND located = 1"
    elif not viewer_is_reviewer:
        # The full public list is the map plus checked rows without a place.
        # Unlocated unchecked leads (most of the backlog) stay in the queue.
        q += " AND (located = 1 OR human_verified = 1)"
    if as_of is not None:
        q += " AND created_at <= ?"
        params.append(as_of)
    q += " ORDER BY created_at DESC LIMIT ?"
    params.append(limit)
    with _conn() as conn:
        rows = conn.execute(q, params).fetchall()
    out = []
    for r in rows:
        row = public_report(_strip_token(dict(r)))
        # external_id of a user report was `user_<ms>`: a value that matches
        # one request in the server's access logs. It has no use in the UI.
        row.pop("external_id", None)
        if not viewer_is_reviewer and row.get("source") == "user" and row.get("created_at") is not None:
            # Round the filing time down to 15 minutes so a published report
            # cannot be matched to a single logged request. Reviewers, and
            # automated sources (public posts anyway), keep exact times.
            row["created_at"] -= row["created_at"] % 900
            row.pop("rewritten_at", None)       # when a volunteer was at work
        out.append(row)
    return out


def _strip_token(row: dict[str, Any]) -> dict[str, Any]:
    """Never let `edit_token` leak through a listing endpoint — it's a
    bearer credential, only handed back once, at creation."""
    row.pop("edit_token", None)
    row.pop("url_key", None)
    return row


def list_reports_admin(
    limit: int = 100, offset: int = 0, verified: Optional[bool] = None,
    status: Optional[str] = None, located_first: bool = False,
) -> dict[str, Any]:
    """
    Every report (located or not), newest first, for the moderation queue.
    `status` filters to one or more of pending/unverified/verified/dismissed/
    irrelevant (comma-separated for several, e.g. "unverified,pending" — the
    volunteer review queue); `verified` is the older boolean filter, kept
    for backward compatibility.
    """
    where = ""
    params: list[Any] = []
    if status is not None:
        wanted = [s.strip() for s in status.split(",") if s.strip()]
        bad = [s for s in wanted if s not in _VALID_STATUSES]
        if bad:
            raise ValueError(f"invalid status '{bad[0]}'")
        where = " WHERE status IN (%s)" % ",".join("?" for _ in wanted)
        params.extend(wanted)
    elif verified is not None:
        where = " WHERE verified = ?"
        params.append(1 if verified else 0)
    with _conn() as conn:
        total = conn.execute(f"SELECT COUNT(*) AS n FROM reports{where}", params).fetchone()["n"]
        rows = conn.execute(
            f"SELECT * FROM reports{where} ORDER BY "
            + ("(lat IS NULL OR lon IS NULL), " if located_first else "")
            + "created_at DESC LIMIT ? OFFSET ?",
            (*params, limit, offset),
        ).fetchall()
    return {"reports": [public_report(_strip_token(dict(r))) for r in rows], "total": total}


def set_verified(report_id: int, verified: bool, by_human: bool = False) -> bool:
    """Legacy boolean toggle, a thin wrapper over `set_status`. Never grants
    "Human verified" unless the caller explicitly says a human did it."""
    return set_status(report_id, "verified" if verified else "unverified", by_human=by_human)


_VALID_STATUSES = {"pending", "unverified", "verified", "dismissed", "irrelevant"}


def set_status(report_id: int, status: str, edited_by: str = "unknown", by_human: bool = False) -> bool:
    """
    A moderator (ADMIN or VERIFIER) sets a report's review status.
    `verified` mirrors status == 'verified' for callers still reading the
    legacy boolean column. Returns False if no such row. Logs a
    `report_history` row (field='status') when the status actually changes.

    `human_verified` (what the public map calls "Human verified") is set only
    when status == 'verified' AND `by_human=True`, which only the admin and
    Pantheon review endpoints pass. Moving off 'verified' always clears it.
    """
    if status not in _VALID_STATUSES:
        raise ValueError(f"invalid status '{status}'")
    with _conn() as conn:
        old_row = conn.execute(
            "SELECT status, human_verified FROM reports WHERE id = ?", (report_id,)
        ).fetchone()
        if old_row is None:
            return False
        now = int(time.time())
        grant = by_human and status == "verified"
        if grant:
            cur = conn.execute(
                "UPDATE reports SET status = ?, verified = 1, human_verified = 1,"
                " human_verified_at = CASE WHEN human_verified = 1 THEN human_verified_at ELSE ? END"
                " WHERE id = ?",
                (status, now, report_id),
            )
        elif status == "verified":
            # A non-human write keeps whatever human flag is already there.
            cur = conn.execute(
                "UPDATE reports SET status = ?, verified = 1 WHERE id = ?", (status, report_id)
            )
        else:
            cur = conn.execute(
                "UPDATE reports SET status = ?, verified = 0, human_verified = 0,"
                " human_verified_at = NULL WHERE id = ?",
                (status, report_id),
            )
        # A human confirming an already-'verified' (bulk-verified) report is a
        # real review: record it so the history agrees with the flag.
        newly_human = grant and not old_row["human_verified"]
        if old_row["status"] != status or newly_human:
            conn.execute(
                "INSERT INTO report_history"
                " (report_id, edited_by, field, old_value, new_value, edited_at)"
                " VALUES (?, ?, 'status', ?, ?, ?)",
                (report_id, edited_by, old_row["status"], status, now),
            )
        return cur.rowcount > 0


# What a person typed, in their own words.
_TEXT_FIELDS = ("title", "body", "reason", "evidence", "impact")


def is_raw(row: dict[str, Any]) -> bool:
    """A person's report nobody has rewritten yet."""
    return row["source"] == "user" and not row["rewritten_at"]


def rewrite_report(report_id: int, text: dict[str, Any], edited_by: str) -> bool:
    """
    Replace what a person wrote with a reviewer's version without names or
    personal data (owner decision 2026-12-25). The original is overwritten, not
    kept: neither in the row nor in the history of earlier edits. Fields the
    reviewer left out become empty. Backups made before still hold it until
    they are rotated out.
    """
    now = int(time.time())
    new = {"title": text["title"], "body": text["reason"], "reason": text["reason"],
           "evidence": text.get("evidence") or None, "impact": text.get("impact") or None}
    with _conn() as conn:
        conn.execute("PRAGMA secure_delete = ON")     # zero the old text in the file too
        cur = conn.execute(
            f"UPDATE reports SET {', '.join(f'{k} = ?' for k in new)}, rewritten_at = ? WHERE id = ? AND source = 'user'",
            (*new.values(), now, report_id))
        if not cur.rowcount:
            return False
        conn.execute("UPDATE report_history SET old_value = NULL, new_value = NULL WHERE report_id = ?"
                     f" AND field IN ({','.join('?' for _ in _TEXT_FIELDS)})", (report_id, *_TEXT_FIELDS))
        conn.execute("INSERT INTO report_history (report_id, edited_by, field, old_value, new_value, edited_at)"
                     " VALUES (?, ?, 'rewritten', NULL, NULL, ?)", (report_id, edited_by, now))
        return True


def public_report(row: dict[str, Any]) -> dict[str, Any]:
    """Coerce the integer human_verified column to the bool the API exposes."""
    row["human_verified"] = bool(row.get("human_verified"))
    row["show_exact"] = bool(row.get("show_exact"))
    return row


def get_report(report_id: int) -> Optional[dict[str, Any]]:
    """Single report, WITH its edit_token — internal/trusted use only
    (checking a caller-supplied token, or the ADMIN edit form). Never
    return this dict straight out of a public endpoint."""
    with _conn() as conn:
        row = conn.execute("SELECT * FROM reports WHERE id = ?", (report_id,)).fetchone()
    return dict(row) if row else None


def get_report_history(report_id: int) -> list[dict[str, Any]]:
    """Full edit trail for one report, newest first — admin/verifier only."""
    with _conn() as conn:
        rows = conn.execute(
            "SELECT * FROM report_history WHERE report_id = ? ORDER BY edited_at DESC",
            (report_id,),
        ).fetchall()
    return [dict(r) for r in rows]


_EDITABLE_FIELDS = {"title", "reason", "evidence", "law", "impact", "category", "show_exact"}


def update_report_fields(report_id: int, fields: dict[str, Any], edited_by: str = "unknown") -> bool:
    """
    Partial update of a report's documentation fields — used by both the
    original submitter's self-edit (token-gated) and ADMIN/VERIFIER's
    correction tool (role-gated). Deliberately excludes status/lat/lon/
    source/etc: status has its own dedicated endpoint, and location edits
    go through a separate, more guarded path.

    Diffs old vs. new per-field and writes one `report_history` row per
    field that actually changed (a no-op edit — same value resubmitted —
    writes nothing), in the same transaction as the update itself.
    """
    updates = {k: v for k, v in fields.items() if k in _EDITABLE_FIELDS and v is not None}
    if "show_exact" in updates:
        updates["show_exact"] = 1 if updates["show_exact"] else 0
    if not updates:
        return False
    set_clause = ", ".join(f"{k} = ?" for k in updates)
    with _conn() as conn:
        old_row = conn.execute(
            f"SELECT {', '.join(updates.keys())}, rewritten_at FROM reports WHERE id = ?", (report_id,)
        ).fetchone()
        if old_row is None:
            return False
        cur = conn.execute(
            f"UPDATE reports SET {set_clause} WHERE id = ?",
            (*updates.values(), report_id),
        )
        now = int(time.time())
        history_rows = [
            # A correction of a rewritten report may take out a name that slipped
            # through, so the history must not keep it.
            (report_id, edited_by, field, None, None, now) if old_row["rewritten_at"] and field in _TEXT_FIELDS
            else (report_id, edited_by, field, old_row[field], str(new_val), now)
            for field, new_val in updates.items()
            if old_row[field] != new_val
        ]
        if history_rows:
            conn.executemany(
                "INSERT INTO report_history"
                " (report_id, edited_by, field, old_value, new_value, edited_at)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                history_rows,
            )
        return cur.rowcount > 0


_FUZZ_SECRET: bytes | None = None


def get_fuzz_secret() -> bytes:
    """
    The key behind the public location blur. 32 random bytes, created on first
    use and stored in the database (app_secrets), so it survives restarts and
    never needs an operator step. Without it the blur offset was a function of
    the report id alone, which anyone could recompute and subtract.
    """
    global _FUZZ_SECRET
    if _FUZZ_SECRET is not None:
        return _FUZZ_SECRET
    with _conn() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO app_secrets (name, value) VALUES ('fuzz', ?)",
            (secrets.token_bytes(32),),
        )
        row = conn.execute("SELECT value FROM app_secrets WHERE name = 'fuzz'").fetchone()
    _FUZZ_SECRET = bytes(row["value"])
    return _FUZZ_SECRET


def fuzz_coords(report_id: int, lat: float, lon: float, radius_m: int = 500) -> tuple[float, float]:
    """
    Displace a report's public coordinates by a deterministic pseudo-random
    offset (same report -> same offset every call, so a marker doesn't jump
    on refresh) within `radius_m` metres. Used for unverified leads so a
    single unconfirmed post can't pinpoint a real address. Verified reports
    are shown at their real location.
    """
    h = hmac.new(get_fuzz_secret(), f"fuzz-{report_id}-{radius_m}".encode(), hashlib.sha256).digest()
    angle = (int.from_bytes(h[:4], "big") / 0xFFFFFFFF) * 2 * math.pi
    frac = int.from_bytes(h[4:8], "big") / 0xFFFFFFFF
    dist = radius_m * math.sqrt(frac)  # sqrt for uniform density over the disc
    dlat = (dist * math.cos(angle)) / 111_320
    dlon = (dist * math.sin(angle)) / (111_320 * math.cos(math.radians(lat)) or 1)
    return round(lat + dlat, 6), round(lon + dlon, 6)


def delete_report(report_id: int, deleted_by: str = "unknown") -> bool:
    """
    Remove a report (spam, false positive, takedown request). Returns False if
    no such row. Leaves a content-free record in report_deletions (who, when,
    which fields were edited by whom) so the audit trail survives the delete.
    """
    with _conn() as conn:
        row = conn.execute(
            "SELECT id, source, category, status FROM reports WHERE id = ?", (report_id,)
        ).fetchone()
        if row is None:
            return False
        trail = [
            {"field": h["field"], "edited_by": h["edited_by"], "edited_at": h["edited_at"]}
            for h in conn.execute(
                "SELECT field, edited_by, edited_at FROM report_history WHERE report_id = ? ORDER BY edited_at",
                (report_id,),
            ).fetchall()
        ]
        conn.execute(
            """INSERT INTO report_deletions (report_id, source, category, status, deleted_by, deleted_at, history)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (report_id, row["source"], _known_slugs(row["category"]), row["status"], deleted_by,
             int(time.time()), json.dumps(trail)),
        )
        cur = conn.execute("DELETE FROM reports WHERE id = ?", (report_id,))
        return cur.rowcount > 0


DELETION_RECORD_RETENTION_DAYS = 365


def _known_slugs(category: Optional[str]) -> str:
    """Only category names the map itself defines. `category` is free text typed
    by anonymous reporters; it must not outlive the report it came from."""
    import lawref  # local import: lawref has no db dependency
    tokens = [t.strip().lower() for t in (category or "").replace("|", ",").replace("/", ",").split(",")]
    return ",".join(t for t in tokens if t in lawref.CATEGORIES)


def list_report_deletions(limit: int = 200) -> list[dict[str, Any]]:
    with _conn() as conn:
        # Retention: deletion records (and the moderator e-mails in their
        # history) are kept a year, then removed.
        conn.execute(
            "DELETE FROM report_deletions WHERE deleted_at < ?",
            (int(time.time()) - DELETION_RECORD_RETENTION_DAYS * 86400,),
        )
        rows = conn.execute(
            "SELECT * FROM report_deletions ORDER BY deleted_at DESC LIMIT ?", (max(1, min(limit, 1000)),)
        ).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["history"] = json.loads(d["history"] or "[]")
        out.append(d)
    return out


def find_url_duplicates() -> list[dict[str, Any]]:
    """
    Reports sharing a non-null url with an earlier row — the case the
    UNIQUE(source, external_id) constraint misses (e.g. the same post
    federated across Mastodon instances under different external_ids).
    Keeps the oldest row per url, flags the rest as duplicates.
    """
    with _conn() as conn:
        rows = conn.execute(
            """
            SELECT id, url, created_at FROM reports
            WHERE url IS NOT NULL AND url != ''
            ORDER BY url, created_at ASC
            """
        ).fetchall()
    seen: set[str] = set()
    dupes: list[dict[str, Any]] = []
    for r in rows:
        if r["url"] in seen:
            dupes.append(dict(r))
        else:
            seen.add(r["url"])
    return dupes


def record_heartbeat(
    *, source: str, ok: bool, found: int = 0,
    latency_ms: Optional[int] = None, detail: str = "",
) -> None:
    """Log one source poll for health tracking and the status endpoint."""
    with _conn() as conn:
        conn.execute(
            "INSERT INTO heartbeats (ran_at, source, ok, found, latency_ms, detail)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (int(time.time()), source, 1 if ok else 0, found, latency_ms, detail),
        )


def source_health(window: int = 20) -> dict[str, dict[str, Any]]:
    """
    Compute a rolling health summary per source from the last `window` polls.
    Returns {source: {success_rate, avg_latency_ms, last_ran, streak_fail}}.
    """
    with _conn() as conn:
        sources = [r["source"] for r in
                   conn.execute("SELECT DISTINCT source FROM heartbeats").fetchall()]
        health: dict[str, dict[str, Any]] = {}
        for s in sources:
            rows = conn.execute(
                "SELECT ok, latency_ms, ran_at FROM heartbeats"
                " WHERE source = ? ORDER BY ran_at DESC LIMIT ?",
                (s, window),
            ).fetchall()
            if not rows:
                continue
            oks = [r["ok"] for r in rows]
            lats = [r["latency_ms"] for r in rows if r["latency_ms"] is not None]
            # Consecutive failures from the most recent poll backwards.
            streak = 0
            for ok in oks:
                if ok:
                    break
                streak += 1
            health[s] = {
                "success_rate": round(sum(oks) / len(oks), 3),
                "avg_latency_ms": round(sum(lats) / len(lats)) if lats else None,
                "last_ran": rows[0]["ran_at"],
                "streak_fail": streak,
                "samples": len(rows),
            }
        return health


def stats() -> dict[str, Any]:
    """Quick counts for the status endpoint, self-check, and the Reports tab."""
    with _conn() as conn:
        total = conn.execute("SELECT COUNT(*) c FROM reports").fetchone()["c"]
        located = conn.execute(
            "SELECT COUNT(*) c FROM reports WHERE located = 1").fetchone()["c"]
        by_source = {
            r["source"]: r["c"] for r in conn.execute(
                "SELECT source, COUNT(*) c FROM reports GROUP BY source").fetchall()
        }
        by_status = {
            r["status"]: r["c"] for r in conn.execute(
                "SELECT status, COUNT(*) c FROM reports GROUP BY status").fetchall()
        }
        human_verified = conn.execute(
            "SELECT COUNT(*) c FROM reports WHERE status = 'verified' AND human_verified = 1"
        ).fetchone()["c"]
        by_category = {
            r["category"]: r["c"] for r in conn.execute(
                "SELECT category, COUNT(*) c FROM reports GROUP BY category").fetchall()
        }
    return {
        "total": total, "located": located, "by_source": by_source,
        "by_status": by_status, "by_category": by_category,
        # Rows a person checked: the only ones the public map shows.
        "human_verified": human_verified,
    }


def law_incident_counts() -> dict[str, int]:
    """How many published (non-dismissed) incidents cite each statute code —
    powers the Law tab, which lists the laws incidents are actually breaking."""
    with _conn() as conn:
        rows = conn.execute(
            "SELECT law, COUNT(*) c FROM reports"
            " WHERE law IS NOT NULL AND law != ''"
            "   AND status NOT IN ('dismissed', 'irrelevant')"
            " GROUP BY law"
        ).fetchall()
    return {r["law"]: r["c"] for r in rows}


# --------------------------------------------------------------------------- #
# Users & sessions                                                             #
# --------------------------------------------------------------------------- #

def _hash_password(password: str, salt: Optional[bytes] = None) -> str:
    """PBKDF2-HMAC-SHA256, stdlib only (no extra dependency). Stored as
    'salt_hex$hash_hex'."""
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 200_000)
    return f"{salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        salt_hex, _ = stored.split("$", 1)
    except ValueError:
        return False
    salt = bytes.fromhex(salt_hex)
    candidate = _hash_password(password, salt)
    return secrets.compare_digest(candidate, stored)


_VALID_ROLES = {"NONE", "VERIFIER", "ADMIN"}


def create_user(
    email: str, password: str, role: str, provider: str = "email",
    accepted_terms: bool = False, verified: bool = True,
) -> Optional[int]:
    """
    Create a user with a hashed password. Returns None if the email is
    already taken. Raises ValueError for an unknown role.

    `role='NONE'` is the self-registration default (Google or email signup)
    — no permissions until an ADMIN promotes the account from /admin. Only
    the admin-only `/api/admin/users` endpoint creates accounts with
    `ADMIN`/`VERIFIER` directly.
    """
    if role not in _VALID_ROLES:
        raise ValueError(f"invalid role '{role}'")
    now = int(time.time())
    with _conn() as conn:
        try:
            cur = conn.execute(
                "INSERT INTO users (email, password_hash, role, provider, created_at, accepted_terms_at,"
                " email_verified_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (email.strip().lower(), _hash_password(password), role, provider, now,
                 now if accepted_terms else None, now if verified else None),
            )
            return cur.lastrowid
        except sqlite3.IntegrityError:
            return None


# ---- two-step sign-in ----------------------------------------------------

def get_totp(user_id: int) -> Optional[dict[str, Any]]:
    with _conn() as conn:
        row = conn.execute(
            "SELECT totp_secret, totp_enabled, totp_last_step FROM users WHERE id = ?", (user_id,)
        ).fetchone()
    if not row:
        return None
    out = dict(row)
    if out.get("totp_secret"):
        try:
            out["totp_secret"] = secretbox.open_(out["totp_secret"])
        except ValueError:
            # Key rotated or row tampered: fail closed (no code can match; an
            # admin reset clears it) instead of answering 500.
            out["totp_secret"] = ""
    return out


def set_totp_pending(user_id: int, secret: str) -> None:
    """Store a freshly generated secret, NOT yet required at sign-in."""
    with _conn() as conn:
        conn.execute(
            "UPDATE users SET totp_secret = ?, totp_enabled = 0, totp_last_step = 0 WHERE id = ?",
            (secretbox.seal(secret), user_id),
        )


def enable_totp(user_id: int, step: int) -> None:
    with _conn() as conn:
        conn.execute("UPDATE users SET totp_enabled = 1, totp_last_step = ? WHERE id = ?", (step, user_id))


def claim_totp_step(user_id: int, step: int) -> bool:
    """
    Atomically take a one-time-code step: True only for the single caller that
    moves totp_last_step forward. Two logins racing with the same code cannot
    both win (check-then-set would let both through).
    """
    with _conn() as conn:
        cur = conn.execute(
            "UPDATE users SET totp_last_step = ? WHERE id = ? AND totp_last_step < ?", (step, user_id, step)
        )
        return cur.rowcount == 1


def delete_other_sessions(user_id: int, keep_token: Optional[str]) -> None:
    """End every session of this user except the one making the change."""
    with _conn() as conn:
        if keep_token:
            conn.execute(
                "DELETE FROM sessions WHERE user_id = ? AND token != ?", (user_id, _session_key(keep_token))
            )
        else:
            conn.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))


def log_admin_action(actor: str, action: str, target: str) -> None:
    """Who did a sensitive thing to whom, kept apart from report content."""
    with _conn() as conn:
        conn.execute(
            "INSERT INTO admin_actions (actor, action, target, at) VALUES (?, ?, ?, ?)",
            (actor, action, target, int(time.time())),
        )


def disable_totp(user_id: int) -> None:
    with _conn() as conn:
        conn.execute(
            "UPDATE users SET totp_secret = NULL, totp_enabled = 0, totp_last_step = 0 WHERE id = ?", (user_id,)
        )


def get_user_by_email(email: str) -> Optional[dict[str, Any]]:
    with _conn() as conn:
        row = conn.execute(
            "SELECT * FROM users WHERE email = ?", (email.strip().lower(),)
        ).fetchone()
    return dict(row) if row else None


EMAIL_TOKEN_TTL_SECONDS = 48 * 3600


def _token_hash(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def create_email_token(user_id: int) -> str:
    """A one-time link token for the mailbox check. Stored hashed; replaces older ones."""
    raw = secrets.token_urlsafe(32)
    with _conn() as conn:
        conn.execute("DELETE FROM email_tokens WHERE user_id = ?", (user_id,))
        conn.execute(
            "INSERT INTO email_tokens (token_hash, user_id, expires_at) VALUES (?, ?, ?)",
            (_token_hash(raw), user_id, int(time.time()) + EMAIL_TOKEN_TTL_SECONDS),
        )
    return raw


def consume_email_token(raw: str) -> Optional[int]:
    """Mark the account verified and return its id, or None for an unknown/expired token."""
    now = int(time.time())
    with _conn() as conn:
        conn.execute("DELETE FROM email_tokens WHERE expires_at < ?", (now,))
        row = conn.execute(
            "SELECT user_id FROM email_tokens WHERE token_hash = ?", (_token_hash(raw or ""),)
        ).fetchone()
        if not row:
            return None
        conn.execute("DELETE FROM email_tokens WHERE token_hash = ?", (_token_hash(raw),))
        conn.execute(
            "UPDATE users SET email_verified_at = COALESCE(email_verified_at, ?) WHERE id = ?",
            (now, row["user_id"]),
        )
        return row["user_id"]


def is_email_verified(user_id: int) -> bool:
    u = get_user_by_id(user_id)
    return bool(u and u.get("email_verified_at"))


def get_user_by_id(user_id: int) -> Optional[dict[str, Any]]:
    with _conn() as conn:
        row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
    return dict(row) if row else None


def list_users() -> list[dict[str, Any]]:
    with _conn() as conn:
        rows = conn.execute(
            "SELECT id, email, role, provider, created_at FROM users ORDER BY created_at ASC"
        ).fetchall()
    return [dict(r) for r in rows]


def count_users(role: Optional[str] = None) -> int:
    with _conn() as conn:
        if role:
            return conn.execute(
                "SELECT COUNT(*) c FROM users WHERE role = ?", (role,)
            ).fetchone()["c"]
        return conn.execute("SELECT COUNT(*) c FROM users").fetchone()["c"]


def update_user_role(user_id: int, role: str) -> bool:
    if role not in _VALID_ROLES:
        raise ValueError(f"invalid role '{role}'")
    with _conn() as conn:
        cur = conn.execute("UPDATE users SET role = ? WHERE id = ?", (role, user_id))
        # The session lifetime depends on the role (admin 12 h, others 7 days)
        # and is fixed at sign-in: a promoted user must sign in again, or a
        # week-long session would outlive the admin cap.
        if cur.rowcount > 0:
            conn.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
        return cur.rowcount > 0


def delete_user(user_id: int) -> bool:
    with _conn() as conn:
        cur = conn.execute("DELETE FROM users WHERE id = ?", (user_id,))
        conn.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
        return cur.rowcount > 0


# Reviewers and volunteers stay signed in a week; the ADMIN session, which can
# delete reports and users, lasts 12 hours. (Both were 14 days.)
SESSION_TTL_SECONDS = 60 * 60 * 24 * 7
ADMIN_SESSION_TTL_SECONDS = 60 * 60 * 12


def _session_key(token: str) -> str:
    """Sessions are stored as SHA-256 of the cookie value, so a copy of the
    database (or a backup) cannot be replayed as logged-in sessions."""
    return hashlib.sha256(token.encode()).hexdigest()


def create_session(user_id: int, via: str = "password") -> str:
    token = secrets.token_urlsafe(32)
    with _conn() as conn:
        role = conn.execute("SELECT role FROM users WHERE id = ?", (user_id,)).fetchone()
        ttl = ADMIN_SESSION_TTL_SECONDS if role and role["role"] == "ADMIN" else SESSION_TTL_SECONDS
        conn.execute(
            "INSERT INTO sessions (token, user_id, expires_at, via) VALUES (?, ?, ?, ?)",
            (_session_key(token), user_id, int(time.time()) + ttl, via),
        )
    return token


def get_session_user(token: str) -> Optional[dict[str, Any]]:
    """Resolve a session token to its user, or None if missing/expired.
    Opportunistically sweeps expired sessions on the way."""
    if not token:
        return None
    now = int(time.time())
    with _conn() as conn:
        row = conn.execute(
            """
            SELECT u.id, u.email, u.role, s.via AS via FROM sessions s
            JOIN users u ON u.id = s.user_id
            WHERE s.token = ? AND s.expires_at > ?
            """,
            (_session_key(token), now),
        ).fetchone()
        conn.execute("DELETE FROM sessions WHERE expires_at <= ?", (now,))
    return dict(row) if row else None


def delete_session(token: str) -> None:
    with _conn() as conn:
        conn.execute("DELETE FROM sessions WHERE token = ?", (_session_key(token),))


# --------------------------------------------------------------------------- #
# Applications — the public "Get involved" tab                                 #
# --------------------------------------------------------------------------- #

_VALID_INTERESTS = {"volunteer", "translator", "coder", "organization", "other"}
_VALID_APP_STATUSES = {"new", "contacted", "closed"}


def create_application(
    *, name: str, email: str, interest: str, message: str = "",
    user_id: Optional[int] = None,
) -> int:
    if interest not in _VALID_INTERESTS:
        raise ValueError(f"invalid interest '{interest}'")
    with _conn() as conn:
        cur = conn.execute(
            "INSERT INTO applications (name, email, interest, message, user_id, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (name.strip(), email.strip().lower(), interest, message.strip(),
             user_id, int(time.time())),
        )
        return cur.lastrowid


def list_applications(status: Optional[str] = None) -> list[dict[str, Any]]:
    where, params = "", []
    if status is not None:
        if status not in _VALID_APP_STATUSES:
            raise ValueError(f"invalid status '{status}'")
        where, params = " WHERE a.status = ?", [status]
    with _conn() as conn:
        rows = conn.execute(
            "SELECT a.*, u.email AS account_email, u.role AS account_role, u.email_verified_at AS email_verified_at"
            " FROM applications a LEFT JOIN users u ON u.id = a.user_id"
            f"{where} ORDER BY a.created_at DESC",
            params,
        ).fetchall()
    return [dict(r) for r in rows]


def get_application(app_id: int) -> Optional[dict[str, Any]]:
    with _conn() as conn:
        row = conn.execute(
            "SELECT a.*, u.email AS account_email, u.role AS account_role, u.email_verified_at AS email_verified_at"
            " FROM applications a LEFT JOIN users u ON u.id = a.user_id"
            " WHERE a.id = ?",
            (app_id,),
        ).fetchone()
    return dict(row) if row else None


def set_application_status(app_id: int, status: str) -> bool:
    if status not in _VALID_APP_STATUSES:
        raise ValueError(f"invalid status '{status}'")
    with _conn() as conn:
        cur = conn.execute("UPDATE applications SET status = ? WHERE id = ?", (status, app_id))
        return cur.rowcount > 0


if __name__ == "__main__":
    init_db()
    print(f"Initialized DB at {DB_PATH}")
    print(json.dumps(stats(), indent=2))
