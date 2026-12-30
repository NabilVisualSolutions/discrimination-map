"""
Incidents: one record per event, with every post or article attached as a source.

A row in `reports` is a lead: one post, video, article or self-filed report. A
row in `incidents` is the event those leads are about. This module owns

  * grouping leads into incidents (conservative; every link can be undone),
  * candidates handed over in chunks, which stay private,
  * agent drafts, the quality gate, and the volunteers who publish a draft as
    an "NVS report",
  * the public read model behind the map, the research page and the CSV export.

Who may do what
  agent token  read the queue, add candidates, submit drafts. Nothing else.
  gate token   pass a draft on to the volunteers, return, reject, merge.
               Cannot publish.
  a volunteer  signed in as VERIFIER or ADMIN: approve (goes live as
               "sources_checked"), refuse, or comment (back to the agents).
               "human_verified" stays where it was: reports.human_verified,
               set only by the admin and Pantheon endpoints. Never set here.

Merging never moves rows: the losing incident keeps its leads and points at the
winner through `merged_into`, so unmerging is one UPDATE.
"""
from __future__ import annotations

import collections
import hashlib
import json
import re
import sqlite3
import threading
import time
import unicodedata
from datetime import date, datetime, timezone
from typing import Any, Iterable, Optional
from urllib.parse import urlparse

import db
import security
import geolocate
import rssfeeds
from rssfeeds import url_key

SCHEMA = """
CREATE TABLE IF NOT EXISTS incidents (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    -- lead: grouped from collected leads, not investigated.
    -- candidate: from a chunk, private until a volunteer approves a draft.
    -- sources_checked: a volunteer approved the NVS report. rejected: not shown.
    review        TEXT NOT NULL DEFAULT 'lead',
    merged_into   INTEGER REFERENCES incidents(id) ON DELETE SET NULL,
    origin        TEXT NOT NULL DEFAULT 'leads',   -- leads | chunk
    title         TEXT,            -- set for candidates, or by an approved report
    category      TEXT,
    occurred_on   TEXT,            -- YYYY-MM-DD, YYYY-MM or YYYY
    place         TEXT,
    lat           REAL,
    lon           REAL,
    report        TEXT,            -- the approved NVS report, JSON
    checked_at    INTEGER,
    claimed_until INTEGER NOT NULL DEFAULT 0,
    claimed_by    TEXT,
    group_key     TEXT,            -- cached features used for grouping, JSON
    first_seen    INTEGER,
    last_seen     INTEGER,
    created_at    INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_incidents_review ON incidents(review);
CREATE INDEX IF NOT EXISTS idx_incidents_seen ON incidents(last_seen);
CREATE INDEX IF NOT EXISTS idx_incidents_merged ON incidents(merged_into);

-- Sources an agent opened. One page may cover several incidents (a register's
-- list page), so a link is unique per incident, not globally.
CREATE TABLE IF NOT EXISTS incident_sources (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    incident_id  INTEGER NOT NULL REFERENCES incidents(id) ON DELETE CASCADE,
    url          TEXT NOT NULL,
    url_key      TEXT NOT NULL,
    publisher    TEXT,
    title        TEXT,
    published_on TEXT,
    supports     TEXT,        -- what the report takes from it; NULL: a page the research found that mentions it
    UNIQUE(incident_id, url_key)
);
CREATE INDEX IF NOT EXISTS idx_incident_sources_key ON incident_sources(url_key);

CREATE TABLE IF NOT EXISTS incident_drafts (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    incident_id  INTEGER NOT NULL REFERENCES incidents(id) ON DELETE CASCADE,
    role         TEXT NOT NULL,            -- researcher | investigator | checker
    agent        TEXT NOT NULL,
    draft_id     INTEGER,                  -- checker: the draft it checked
    verdict      TEXT,                     -- checker: supported | not_supported
    payload      TEXT NOT NULL,
    state        TEXT NOT NULL DEFAULT 'open',
                 -- open (at the gate) | ready (with the volunteers) | approved | returned | refused | rejected
    created_at   INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_incident_drafts ON incident_drafts(incident_id, id);

-- One row per item ever handed over, so the same chunk twice adds nothing.
CREATE TABLE IF NOT EXISTS chunk_items (
    item_key     TEXT PRIMARY KEY,
    chunk        TEXT NOT NULL,
    incident_id  INTEGER REFERENCES incidents(id) ON DELETE SET NULL,
    given        TEXT NOT NULL,            -- what was handed over, JSON; never shown publicly
    created_at   INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS incident_log (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    incident_id  INTEGER NOT NULL,
    actor        TEXT NOT NULL,
    action       TEXT NOT NULL,
    detail       TEXT,
    at           INTEGER NOT NULL
);

-- Is a collected post about a real incident, or is it opinion, politics and so
-- on? An agent's judgement. It only decides what the research page lists.
CREATE TABLE IF NOT EXISTS incident_sorting (
    incident_id  INTEGER PRIMARY KEY REFERENCES incidents(id) ON DELETE CASCADE,
    verdict      TEXT NOT NULL,            -- real | not | unsure
    actor        TEXT NOT NULL,
    at           INTEGER NOT NULL
);

-- Where a collected incident happened, looked up by an agent in what sources
-- published. lat NULL: looked, and no source names a street or building.
CREATE TABLE IF NOT EXISTS incident_pins (
    incident_id  INTEGER PRIMARY KEY REFERENCES incidents(id) ON DELETE CASCADE,
    place        TEXT,
    lat          REAL,
    lon          REAL,
    exact        INTEGER NOT NULL DEFAULT 0,   -- 1: the street or building, 0: its town
    source_url   TEXT,
    actor        TEXT NOT NULL,
    at           INTEGER NOT NULL
);

-- Bumped by triggers on every change to a report or an incident, whoever makes
-- it, so the cached public list can never outlive a takedown or a dismissal.
CREATE TABLE IF NOT EXISTS incident_rev (id INTEGER PRIMARY KEY CHECK (id = 1), n INTEGER NOT NULL);
INSERT OR IGNORE INTO incident_rev (id, n) VALUES (1, 0);
"""


def _triggers() -> str:
    out = []
    for table in ("reports", "incidents", "incident_sources", "incident_sorting", "incident_pins"):
        for op in ("INSERT", "UPDATE", "DELETE"):
            # A report not grouped yet is in no list. Without this, each post the
            # collector stores would make the next visitor rebuild everything.
            when = {"INSERT": "WHEN NEW.incident_id IS NOT NULL ", "DELETE": "WHEN OLD.incident_id IS NOT NULL ",
                    "UPDATE": "WHEN NEW.incident_id IS NOT NULL OR OLD.incident_id IS NOT NULL "}[op] if table == "reports" else ""
            out.append(f"CREATE TRIGGER IF NOT EXISTS trg_{table}_{op.lower()}_rev AFTER {op} ON {table} {when}"
                       "BEGIN UPDATE incident_rev SET n = n + 1 WHERE id = 1; END;")
    return "\n".join(out)


def init() -> None:
    """Create tables and columns. Safe on a populated production database."""
    with db._conn() as conn:
        conn.executescript(SCHEMA)
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(reports)")}
        if "incident_id" not in cols:
            conn.execute("ALTER TABLE reports ADD COLUMN incident_id INTEGER")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_reports_incident ON reports(incident_id)")
        conn.executescript(_triggers())


# --------------------------------------------------------------------------- #
# Grouping leads into incidents                                                #
# --------------------------------------------------------------------------- #

WINDOW_S = 3 * 86400        # a lead joins an incident seen at most this long ago
MAX_SPAN_S = 14 * 86400     # and never one that began longer ago than this

# What was attacked and how, across the languages the collector reads. Two posts
# in different languages about one attack share these even with no common word.
_TARGETS = {
    "mosque": r"mosque|mosqu[ée]e|moschee|mezquita|moschea|moskee|mosk[ée]\b|mesquita|meczet|cami\b|islamic (?:cent|dawah|assoc)|мечет|مسجد",
    "synagogue": r"synagog|sinagog|синагог|كنيس",
    "refugee": r"refugee|asylum|flüchtling|geflüchtet|asylbewerber|asylunterkunft|réfugié|refugiad|rifugiat|vluchteling|asielzoeker|беженц|لاجئ",
    "church": r"\bchurch|\bkirche|\béglise|\biglesia|\bchiesa",
    "cemetery": r"cemetery|graveyard|friedhof|cimetière|cementerio|cimitero",
    "memorial": r"memorial|gedenk|mahnmal|stolperstein",
    "school": r"\bschool|\bschule|\bécole|\bescuela|\bscuola",
    "pride": r"\bpride\b|\bcsd\b|gay bar|queer",
}
_ACTS = {
    "shooting": r"shooting|shooter|\bshot\b|gunman|gunfire|schüsse|schießerei|erschossen|fusillade|tireur|tiroteo|sparatoria|schietpartij|стрельб|إطلاق نار",
    "arson": r"arson|set (?:on )?fire|firebomb|torched|brandanschlag|brandstiftung|angezündet|incendi|brandstichting|поджог|حرق",
    "stabbing": r"stabb|knife|messer|niedergestochen|poignard|couteau|apuñal|cuchill|accoltell|coltell|mes(?:aanval|steek)",
    "vandalism": r"vandal|graffiti|swastika|hakenkreuz|defaced|desecrat|geschändet|schändung|beschmiert|croix gammée|profan|esvástica|svastic",
    "march": r"\bmarch\b|\brally\b|aufmarsch|kundgebung|\bdemo\b",
}
# Acts that tell two events apart. "Swastika" or "rally" also turns up as detail
# in posts about a shooting, so those do not.
_HARD_ACTS = frozenset({"shooting", "arson", "stabbing"})
_TARGET_RX = {k: re.compile(v, re.I) for k, v in _TARGETS.items()}
_ACT_RX = {k: re.compile(v, re.I) for k, v in _ACTS.items()}
_URL_IN_TEXT = re.compile(r"https?://[^\s<>\"')\]]+", re.I)
_WORD = re.compile(r"[^\W\d_]{4,}")
_STOP = frozenset("""about after again against also amid been before being between could does from have here
into just like many more most much news only other over police said same says some such than that their them then
there these they this those today were what when where which while will with would year years your breaking video
nach auch aber alle beim dass dein denn dies diese dieser dieses doch durch eine einem einen einer eines etwas
gegen haben hatte heute hier jetzt kann kein keine mehr mein nicht noch oder ohne schon sehr sein seine sich sind
über unter viel vom wegen weil wenn werden wieder wird wurde wurden zwischen polizei
avec dans depuis elle entre être leur mais même nous pour plus sans sont sous tout tous très vous cette
para como pero este esta esto desde donde entre porque sobre todo todos tras della delle degli dopo sono questa
attack attacks attacked angriff angriffe attaque ataque attacco racist racism rassismus rassistisch rechtsextrem
rechtsextremismus nazi nazis neonazi neonazis fascist fascism antisemitism islamophobia https http www html""".split())


def _fold(s: str) -> str:
    s = unicodedata.normalize("NFKD", s.lower())
    return "".join(c for c in s if not unicodedata.combining(c))


def features(title: str, body: Optional[str], url: Optional[str], place: Optional[str]) -> dict[str, Any]:
    text = f"{title or ''} {body or ''}"
    plain = _URL_IN_TEXT.sub(" ", text)
    skip = set(_WORD.findall(_fold(place or "")))
    words = [w for w in _WORD.findall(_fold(plain)) if w not in _STOP and w not in skip]
    links = {url_key(u.rstrip(".,;:!?…")) for u in _URL_IN_TEXT.findall(text) if not u.endswith(("...", "…"))}
    if url:
        links.add(url_key(url))
    return {
        "t": sorted(k for k, rx in _TARGET_RX.items() if rx.search(plain)),
        "a": sorted(k for k, rx in _ACT_RX.items() if rx.search(plain)),
        "w": sorted(set(words))[:60],
        "l": sorted(x for x in links if len(urlparse("//" + x).path) > 1),
        "h": rssfeeds.normalize_title(title or "")[:200],
    }


def same_event(a: dict[str, Any], b: dict[str, Any], same_town: bool) -> bool:
    """Do two leads, close in time, describe one event? Errs towards no."""
    if set(a["l"]) & set(b["l"]):
        return True
    if len(a["h"]) >= 25 and a["h"] == b["h"]:
        return True
    wa, wb = set(a["w"]), set(b["w"])
    overlap = len(wa & wb) / max(1, min(len(wa), len(wb))) if min(len(wa), len(wb)) >= 4 else 0.0
    if not same_town:
        return overlap >= 0.7 and len(wa & wb) >= 6
    acts_a, acts_b = set(a["a"]), set(b["a"])
    hard_a, hard_b = acts_a & _HARD_ACTS, acts_b & _HARD_ACTS
    if hard_a and hard_b and not hard_a & hard_b:
        return False                          # an arson is not a shooting
    if set(a["t"]) & set(b["t"]):
        # Same kind of target in the same town in the same days. A named act on
        # at least one side keeps "mosque opens its doors" out.
        return bool(acts_a | acts_b)
    return overlap >= 0.5 and len(wa & wb) >= 3


_town_cache: dict[str, bool] = {}


def is_town(place: Optional[str]) -> bool:
    """False for a country, a US state or a German Land: too wide to group by."""
    if not place or place == "user-reported":
        return False
    if place not in _town_cache:
        name = place.rsplit(",", 1)[0].strip().lower()
        world = geolocate._load_world()
        coarse = geolocate._is_coarse((0.0, 0.0, place))
        listed = world.get(name) or []
        _town_cache[place] = not coarse and ("," in place or any(c[4] == "c" for c in listed))
    return _town_cache[place]


class _Index:
    """Open incidents, looked up by link, headline and place."""

    def __init__(self) -> None:
        self.items: dict[int, dict[str, Any]] = {}
        self.by_place: dict[str, list[int]] = collections.defaultdict(list)
        self.by_link: dict[str, int] = {}
        self.by_head: dict[str, int] = {}

    def add(self, iid: int, f: dict[str, Any], place: Optional[str], first: int, last: int) -> None:
        self.items[iid] = {"f": f, "place": place, "first": first, "last": last}
        self.by_place[place or ""].append(iid)
        self._keys(iid, f)

    def _keys(self, iid: int, f: dict[str, Any]) -> None:
        for link in f["l"]:
            self.by_link.setdefault(link, iid)
        if len(f["h"]) >= 25:
            self.by_head.setdefault(f["h"], iid)

    def _live(self, iid: int, ts: int) -> bool:
        it = self.items[iid]
        return it["first"] - WINDOW_S <= ts <= it["last"] + WINDOW_S and ts - it["first"] <= MAX_SPAN_S

    def find(self, f: dict[str, Any], place: Optional[str], ts: int) -> Optional[int]:
        for iid in [self.by_link.get(x) for x in f["l"]] + [self.by_head.get(f["h"])]:
            if iid is not None and self._live(iid, ts):
                other = self.items[iid]["place"]
                # One headline, two towns: two events ("Mosque attacked").
                if not (is_town(place) and is_town(other) and place != other):
                    return iid
        town = is_town(place)
        for iid in reversed(self.by_place.get(place or "", [])):
            if place and self._live(iid, ts) and same_event(f, self.items[iid]["f"], town):
                return iid
        return None

    def join(self, iid: int, f: dict[str, Any], ts: int) -> None:
        it = self.items[iid]
        it["first"], it["last"] = min(it["first"], ts), max(it["last"], ts)
        # Links and headline widen the group. Its words stay those of the first
        # lead, so it cannot drift from one event to the next. Its target and act
        # are what at least a quarter of its leads name, so one odd post that
        # happened to come first does not define the event.
        g = it["f"]
        g["l"] = sorted(set(g["l"]) | set(f["l"]))[:40]
        for key, counts in (("t", "tc"), ("a", "ac")):
            c = g.setdefault(counts, {k: 1 for k in g[key]})
            for k in f[key]:
                c[k] = c.get(k, 0) + 1
        g["n"] = g.get("n", 1) + 1
        for key, counts in (("t", "tc"), ("a", "ac")):
            g[key] = sorted(k for k, v in g[counts].items() if v * 4 >= g["n"])
        self._keys(iid, f)

    def overlapping(self, changed: set[int]) -> list[tuple[int, int]]:
        """(loser, winner) pairs: groups in one town that grew into one event."""
        pairs, gone = [], set()
        for place in {self.items[i]["place"] for i in changed}:
            if not is_town(place):
                continue
            big = sorted((i for i in self.by_place[place or ""] if self.items[i]["f"].get("n", 1) >= 3),
                         key=lambda i: (-self.items[i]["f"]["n"], i))
            for k, win in enumerate(big):
                for lose in big[k + 1:]:
                    a, b = self.items[win], self.items[lose]
                    if win in gone or lose in gone or not (win in changed or lose in changed):
                        continue
                    near = a["first"] - WINDOW_S <= b["last"] and b["first"] <= a["last"] + WINDOW_S
                    if near and set(a["f"]["t"]) & set(b["f"]["t"]) and same_event(a["f"], b["f"], True):
                        pairs.append((lose, win))
                        gone.add(lose)
        return pairs


_assign_lock = threading.Lock()


def assign_new(limit: Optional[int] = None) -> int:
    """
    Attach every lead without an incident to one. Runs after each collector
    beat and once at start (the backfill). Returns how many were attached.

    A report filed by a person is always its own incident: it is never folded
    into a group by a guess.
    """
    with _assign_lock, db._conn() as conn:
        rows = conn.execute(
            "SELECT id, source, title, body, url, place, COALESCE(occurred_at, created_at) AS ts"
            " FROM reports WHERE incident_id IS NULL ORDER BY ts, id" + (" LIMIT ?" if limit else ""),
            (limit,) if limit else ()).fetchall()
        if not rows:
            return 0
        idx = _Index()
        # Merged entries are compared too, so a new post about a grouped event
        # lands in that group (through `merged_into`) and not in a new entry.
        merged = set()
        for r in conn.execute(
                "SELECT id, merged_into, group_key, place, first_seen, last_seen FROM incidents WHERE origin = 'leads'"
                " AND review != 'rejected' AND group_key IS NOT NULL AND last_seen >= ?"
                " ORDER BY id", (rows[0]["ts"] - WINDOW_S,)):
            if r["merged_into"] is not None:
                merged.add(r["id"])
            idx.add(r["id"], json.loads(r["group_key"]), r["place"], r["first_seen"], r["last_seen"])
        now = int(time.time())
        links, touched = [], set()
        for r in rows:
            if r["source"] == "user":
                iid = conn.execute(
                    "INSERT INTO incidents (first_seen, last_seen, created_at) VALUES (?, ?, ?)",
                    (r["ts"], r["ts"], now)).lastrowid
            else:
                f = features(r["title"], r["body"], r["url"], r["place"])
                iid = idx.find(f, r["place"], r["ts"])
                if iid is None:
                    iid = conn.execute(
                        "INSERT INTO incidents (place, group_key, first_seen, last_seen, created_at)"
                        " VALUES (?, ?, ?, ?, ?)", (r["place"], json.dumps(f), r["ts"], r["ts"], now)).lastrowid
                    idx.add(iid, f, r["place"], r["ts"], r["ts"])
                else:
                    idx.join(iid, f, r["ts"])
                    touched.add(iid)
            links.append((iid, r["id"]))
        conn.executemany("UPDATE reports SET incident_id = ? WHERE id = ?", links)
        conn.executemany("UPDATE incidents SET group_key = ?, first_seen = ?, last_seen = ? WHERE id = ?",
                         [(json.dumps(idx.items[i]["f"]), idx.items[i]["first"], idx.items[i]["last"], i)
                          for i in touched])
        # Never automatic for an incident the gate has already decided on.
        for lose, win in idx.overlapping(touched):
            if lose in merged or win in merged:
                continue
            done = conn.execute("UPDATE incidents SET merged_into = ? WHERE id = ? AND review = 'lead'"
                                " AND NOT EXISTS (SELECT 1 FROM incident_log WHERE incident_id = ? AND action = 'restore')",
                                (win, lose, lose))
            if done.rowcount:
                _log(conn, lose, "grouping", "merge", str(win))
        return len(links)


def backfill(batch: int = 1000) -> int:
    """Group everything already stored, a batch per transaction: one long write
    lock would turn away a person filing a report in the meantime."""
    total = 0
    while n := assign_new(batch):
        total += n
        time.sleep(0.05)
    return total


# --------------------------------------------------------------------------- #
# Public read model                                                            #
# --------------------------------------------------------------------------- #

# Which lead speaks for the group: a person-checked one, then news, then posts.
_SOURCE_RANK = {"user": 0, "rss": 1, "news": 1, "wikipedia": 2, "youtube": 3, "reddit": 4, "mastodon": 5, "bluesky": 5}
_cache: dict[bool, tuple[tuple, list[dict[str, Any]]]] = {}
_cache_lock = threading.Lock()
_build_lock = threading.Lock()


def country_of(place: Optional[str]) -> Optional[str]:
    """ISO code from a stored place name ("Halle, DE", "Germany"), or None."""
    if not place or place == "user-reported":
        return None
    m = re.search(r",\s*([A-Z]{2})$", place)
    if m:
        return "GB" if m.group(1) == "UK" else m.group(1)
    return _country_names().get(place.lower())


_names: dict[str, str] = {}


def _country_names() -> dict[str, str]:
    if not _names:
        for key, rows in geolocate._load_world().items():
            for r in rows:
                if r[4] == "n":
                    _names.setdefault(key, r[5])
                    _names.setdefault(r[2].lower(), r[5])
    return _names


def _day(ts: int) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d")


# Reports whose text the public incident pages show.
_READABLE = "((status = 'unverified' AND located = 1) OR (status = 'verified' AND human_verified = 1))"
# A collected lead without a known place counts on the research page too (owner
# decision 2026-12-25), but nobody has read it and many name private people. An
# incident made only of these is `unread`: its text, place name and links stay
# here. What a person filed needs a place or a reviewer first.
_PUBLIC = f"({_READABLE} OR (status = 'unverified' AND source != 'user'))"


def snapshot(reviewer: bool) -> list[dict[str, Any]]:
    """Every visible incident, newest first. Cached until any row changes."""
    with _build_lock:           # visitors arriving together wait for one rebuild instead of each doing it
        return _snapshot(reviewer)


def _snapshot(reviewer: bool) -> list[dict[str, Any]]:
    with db._conn() as conn:
        rev = (db.DB_PATH, conn.execute("SELECT n FROM incident_rev WHERE id = 1").fetchone()["n"])
        with _cache_lock:
            hit = _cache.get(reviewer)
        if hit and hit[0] == rev:
            return hit[1]
        where = ("status NOT IN ('dismissed', 'irrelevant')" if reviewer else
                 _PUBLIC)
        leads: dict[int, list[sqlite3.Row]] = collections.defaultdict(list)
        merged = {r["id"]: r["merged_into"] for r in conn.execute(
            "SELECT id, merged_into FROM incidents WHERE merged_into IS NOT NULL")}
        for r in conn.execute(
                "SELECT id, source, source_name, title, category, law, status, human_verified, show_exact, lat, lon,"
                " rewritten_at, place, located, created_at, COALESCE(occurred_at, created_at) AS ts, incident_id"
                f" FROM reports WHERE incident_id IS NOT NULL AND {where}"):
            leads[_root(r["incident_id"], merged)].append(r)
        n_src = dict(conn.execute("SELECT incident_id, COUNT(*) FROM incident_sources GROUP BY incident_id").fetchall())
        verdicts = dict(conn.execute("SELECT incident_id, verdict FROM incident_sorting").fetchall())
        # Once an incident has a draft, the draft and the gate decide what is shown:
        # a street they withhold must not come back through a looked-up pin.
        pins = {r["incident_id"]: r for r in conn.execute(
            "SELECT * FROM incident_pins WHERE lat IS NOT NULL AND incident_id NOT IN"
            " (SELECT incident_id FROM incident_drafts WHERE role = 'investigator')")}
        out = []
        for inc in conn.execute("SELECT * FROM incidents WHERE merged_into IS NULL AND review != 'rejected'"):
            group = leads.get(inc["id"], [])
            checked = inc["review"] == "sources_checked"
            if not group and not checked:
                continue                    # private candidate, or every lead was taken down
            unread = False
            if not reviewer:
                readable = [g for g in group if g["located"] or g["status"] == "verified"]
                unread = not readable and not checked
                group = group if unread else readable
            x = _compose(inc, group, n_src.get(inc["id"], 0))
            found = pins.get(inc["id"])
            # A volunteer's approval and a person's own choice both beat a looked-up pin.
            if found and not unread and x["review"] == "lead" and not x["user_filed"]:
                x.update(lat=found["lat"], lon=found["lon"], place=found["place"], country=country_of(found["place"]),
                         own_location=True, town_only=not found["exact"])
            if unread:      # blank here, so that search, CSV and agents cannot reach it either
                x.update(title="", place=None, law=None, report_id=None, lat=None, lon=None)
            out.append({**x, "unread": unread, "verdict": verdicts.get(inc["id"])})
    out.sort(key=lambda x: (x["ts"], x["id"]), reverse=True)
    with _cache_lock:
        _cache[reviewer] = (rev, out)
    return out


def _root(iid: int, merged: dict[int, int]) -> int:
    seen = set()
    while iid in merged and iid not in seen:
        seen.add(iid)
        iid = merged[iid]
    return iid


def _compose(inc: sqlite3.Row, group: list[sqlite3.Row], n_sources: int) -> dict[str, Any]:
    human = any(g["human_verified"] and g["status"] == "verified" for g in group)
    # The entry others were merged into decides title, place and pin: a merged
    # post with a wrong or vaguer place must not move them.
    lead = min(group, key=lambda g: (not (g["human_verified"] and g["status"] == "verified"), not g["located"],
                                     g["incident_id"] != inc["id"], _SOURCE_RANK.get(g["source"], 9), g["ts"], g["id"])) if group else None
    checked = inc["review"] == "sources_checked"
    # Categories: the approved report's, else the group's most common specific one.
    if checked and inc["category"]:
        category = inc["category"]
    elif human or len(group) < 3:
        category = lead["category"]
        if category == "far_right_mention":
            category = next((g["category"] for g in group if g["category"] != category), category)
    else:
        counts = collections.Counter(g["category"] for g in group if g["category"] != "far_right_mention")
        category = counts.most_common(1)[0][0] if counts else lead["category"]
    place = (inc["place"] if checked else None) or (lead["place"] if lead else inc["place"])
    # The date basis is stated, never implied: a post's date is when it was
    # collected, which is not when the event happened.
    if checked and inc["occurred_on"]:
        when, basis = inc["occurred_on"], "checked"
        ts = _ts_of(when)
    else:
        first = min(g["ts"] for g in group) if group else inc["created_at"]
        ts = first
        when = _day(first)
        basis = "stated" if lead and lead["ts"] != lead["created_at"] else "collected"
    return {
        "id": inc["id"],
        "report_id": lead["id"] if lead else None,
        "title": (inc["title"] if checked and inc["title"] else None) or (lead["title"] if lead else inc["title"]),
        "category": category,
        "categories": sorted({c for g in group for c in _split(g["category"])} | set(_split(category))),
        "law": lead["law"] if lead else None,
        "place": place,
        "country": country_of(place),
        "lat": inc["lat"] if checked and inc["lat"] is not None else (lead["lat"] if lead else None),
        "lon": inc["lon"] if checked and inc["lon"] is not None else (lead["lon"] if lead else None),
        "own_location": bool(checked and inc["lat"] is not None),
        "private_place": bool(checked and inc["report"] and json.loads(inc["report"]).get("private_place")),
        "date": when, "date_basis": basis, "ts": ts,
        "created_at": min((g["created_at"] for g in group), default=inc["created_at"]),
        "review": "human" if human else "sources" if checked else "lead",
        "status": lead["status"] if lead else "unverified",
        "show_exact": bool(lead and lead["show_exact"]),
        "user_filed": bool(lead and lead["source"] == "user"),
        "raw": bool(lead and db.is_raw(lead)),
        "lead_sources": dict(collections.Counter(g["source"] for g in group)),
        "n_leads": len(group), "n_sources": n_sources,
        "has_report": bool(checked and inc["report"]),
    }


def _split(category: Optional[str]) -> list[str]:
    return [c.strip().lower() for c in re.split(r"[,|/]", category or "") if c.strip()]


def _ts_of(when: str) -> int:
    parts = [int(p) for p in when.split("-")]
    y, m, d = (parts + [1, 1])[:3]
    return int(datetime(y, m, d, 12, tzinfo=timezone.utc).timestamp())


def revision() -> int:
    with db._conn() as conn:
        return conn.execute("SELECT n FROM incident_rev WHERE id = 1").fetchone()["n"]


def is_real(x: dict[str, Any]) -> bool:
    """Does the research page list it (owner decision 2026-12-25: real incidents
    only)? What a person filed or checked always counts. A collected post judged
    not to be an incident does not, and one without a place must be judged real."""
    if x["review"] != "lead" or x["user_filed"]:
        return True
    if x["verdict"] in ("real", "not"):
        return x["verdict"] == "real"
    return x["lat"] is not None


def query(items: Iterable[dict[str, Any]], *, q: str = "", category: str = "", country: str = "",
          review: str = "", date_from: str = "", date_to: str = "", context: bool = True,
          placed: str = "") -> list[dict[str, Any]]:
    """Filter a snapshot. `context=False` leaves out the catch-all category;
    `placed` is "yes" (has a point on the map), "no" or "" for both."""
    needle = _fold(q.strip())
    out = []
    for x in items:
        if category and category not in x["categories"]:
            continue
        if not context and not category and x["category"] == "far_right_mention" and x["review"] == "lead":
            continue
        if country and x["country"] != country:
            continue
        if review and x["review"] != review:
            continue
        if placed and (x["lat"] is not None) != (placed == "yes"):
            continue
        if date_from and x["date"][:len(date_from)] < date_from[:len(x["date"])]:
            continue
        if date_to and x["date"][:len(date_to)] > date_to[:len(x["date"])]:
            continue
        if needle and needle not in _fold(f"{x['title']} {x['place'] or ''}") and needle != str(x["id"]):
            continue
        out.append(x)
    return out


def stats(items: list[dict[str, Any]]) -> dict[str, Any]:
    """Counts behind the charts. Every number is a count of incidents."""
    by_day, by_cat, by_country, by_place = (collections.Counter() for _ in range(4))
    by_review, by_source, by_basis = (collections.Counter() for _ in range(3))
    cat_day: dict[str, collections.Counter] = collections.defaultdict(collections.Counter)
    leads = 0
    for x in items:
        c = _split(x["category"])[0] if _split(x["category"]) else "other"
        by_cat[c] += 1
        by_review[x["review"]] += 1
        by_basis[x["date_basis"]] += 1
        by_country[x["country"] or ""] += 1
        if x["place"] and is_town(x["place"]):
            by_place[x["place"]] += 1
        for s in x["lead_sources"]:
            by_source[s] += 1
        leads += x["n_leads"]
        if len(x["date"]) == 10:
            by_day[x["date"]] += 1
            cat_day[c][x["date"]] += 1
    return {
        "total": len(items), "leads": leads, "unplaced": sum(x["lat"] is None for x in items),
        "by_day": dict(sorted(by_day.items())),
        "by_category": dict(by_cat.most_common()),
        "by_country": dict(by_country.most_common()),
        "by_place": dict(by_place.most_common(15)),
        "by_review": dict(by_review), "by_source": dict(by_source.most_common()), "by_date_basis": dict(by_basis),
        "category_by_day": {k: dict(sorted(v.items())) for k, v in cat_day.items()},
    }


def public_file(incident_id: int, reviewer: bool = False) -> Optional[dict[str, Any]]:
    """One incident with its sources and NVS report, or None when not visible."""
    with db._conn() as conn:
        merged = {r["id"]: r["merged_into"] for r in conn.execute(
            "SELECT id, merged_into FROM incidents WHERE merged_into IS NOT NULL")}
    root = _root(incident_id, merged)
    item = next((x for x in snapshot(reviewer) if x["id"] == root), None)
    if item is None:
        return None
    if item["unread"]:
        return {**item, "nvs_report": None, "checked_at": None, "sources": [], "mentions": [], "leads": []}
    members = [root] + [i for i in merged if _root(i, merged) == root]
    marks = ",".join("?" for _ in members)
    where = "status NOT IN ('dismissed', 'irrelevant')" if reviewer else _READABLE
    with db._conn() as conn:
        inc = conn.execute("SELECT report, checked_at, review FROM incidents WHERE id = ?", (root,)).fetchone()
        leads = [dict(r) for r in conn.execute(
            "SELECT id, source, source_name, title, body, url, reason, evidence, impact, law, category, status,"
            " human_verified, created_at FROM reports"
            f" WHERE incident_id IN ({marks}) AND {where} ORDER BY created_at, id", members)]
        sources = [dict(r) for r in conn.execute(
            "SELECT url, publisher, title, published_on, supports FROM incident_sources"
            " WHERE incident_id = ? ORDER BY id", (root,))]
    # Every link that mentions the incident is listed. The text of each post is
    # only carried for the one that speaks for the group.
    for lead in leads:
        if lead["id"] != item["report_id"]:
            for k in ("body", "reason", "evidence", "impact"):
                del lead[k]
    approved = inc["review"] == "sources_checked" and inc["report"]
    return {**item, "nvs_report": json.loads(inc["report"]) if approved else None,
            "checked_at": inc["checked_at"] if approved else None,
            "sources": [s for s in sources if s["supports"]] if approved else [],
            "mentions": [s for s in sources if not s["supports"]] if approved else [],
            "leads": leads}


# --------------------------------------------------------------------------- #
# Chunks, the agent queue and drafts                                           #
# --------------------------------------------------------------------------- #

def _log(conn: sqlite3.Connection, iid: int, actor: str, action: str, detail: str = "") -> None:
    conn.execute("INSERT INTO incident_log (incident_id, actor, action, detail, at) VALUES (?, ?, ?, ?, ?)",
                 (iid, actor, action, detail[:1000], int(time.time())))


def item_key(item: dict[str, Any]) -> str:
    basis = "|".join(rssfeeds.normalize_title(str(item.get(k) or "")) for k in ("title", "date", "place"))
    return hashlib.sha256(basis.encode()).hexdigest()


def add_candidates(chunk: str, items: list[dict[str, Any]], actor: str) -> list[dict[str, Any]]:
    """
    Queue items from a chunk. A chunk is a lead, never a source: its links are
    handed to the investigator as hints and are not stored as sources.
    """
    out = []
    snap = snapshot(True)
    with db._conn() as conn:
        conn.execute("BEGIN IMMEDIATE")
        for it in items:
            key = item_key(it)
            had = conn.execute("SELECT incident_id FROM chunk_items WHERE item_key = ?", (key,)).fetchone()
            if had:
                out.append({"title": it["title"], "result": "already_given", "incident_id": had["incident_id"]})
                continue
            now = int(time.time())
            known = _corrects(conn, it)
            if known is not None:
                changed = _correct(conn, known, it, actor)
                conn.execute("INSERT INTO chunk_items (item_key, chunk, incident_id, given, created_at)"
                             " VALUES (?,?,?,?,?)", (key, chunk, known, json.dumps(it, ensure_ascii=False), now))
                out.append({"title": it["title"], "result": "updated", "incident_id": known, "changed": changed})
                continue
            iid = conn.execute(
                "INSERT INTO incidents (review, origin, title, occurred_on, place, created_at)"
                " VALUES ('candidate', 'chunk', ?, ?, ?, ?)",
                (it["title"], it.get("date") if valid_date(it.get("date")) else None, it.get("place"), now)).lastrowid
            conn.execute("INSERT INTO chunk_items (item_key, chunk, incident_id, given, created_at) VALUES (?,?,?,?,?)",
                         (key, chunk, iid, json.dumps(it, ensure_ascii=False), now))
            _log(conn, iid, actor, "candidate", chunk)
            out.append({"title": it["title"], "result": "queued", "incident_id": iid,
                        "possible_matches": _matches(conn, snap, iid, it)})
    return out


def swapped(day: Optional[str]) -> Optional[str]:
    """2026-12-09 for 2026-09-12: the date somebody gets by mixing up day and month."""
    if not day or len(day) != 10 or not valid_date(day):
        return None
    y, m, d = day.split("-")
    return f"{y}-{d}-{m}" if m != d and int(d) <= 12 else None


# Pages that stand for exactly one incident. Most links do not: a register's
# list page or a yearly summary covers many.
_OWN_PAGE = re.compile(r"^berliner-register\.de/(?:[a-z]{2}/)?vorfall/[^/]+$")


def _corrects(conn: sqlite3.Connection, it: dict[str, Any]) -> Optional[int]:
    """
    The incident this item is a corrected version of, or None. Only when that is
    certain: the item says so, both name the same single-incident page, or title
    and place are the same and the dates differ by a day/month mix-up or because
    one was missing. Anything less sure is reported as a possible match.
    """
    if it.get("corrects"):
        r = conn.execute("SELECT id, merged_into FROM incidents WHERE id = ?", (it["corrects"],)).fetchone()
        return (r["merged_into"] or r["id"]) if r else None
    pages = {k for k in map(url_key, it.get("links") or []) if _OWN_PAGE.match(k)}
    title, place = (rssfeeds.normalize_title(str(it.get(k) or "")) for k in ("title", "place"))
    day = it.get("date") if valid_date(it.get("date")) else None
    for r in conn.execute("SELECT c.given, i.id, i.merged_into, i.occurred_on FROM chunk_items c JOIN incidents i"
                          " ON i.id = c.incident_id ORDER BY c.created_at DESC, c.rowid DESC"):
        g = json.loads(r["given"])
        if pages and pages & set(map(url_key, g.get("links") or [])):
            return r["merged_into"] or r["id"]
        same = title == rssfeeds.normalize_title(g["title"]) and place == rssfeeds.normalize_title(g.get("place") or "")
        was = r["occurred_on"]
        if same and (not day or not was or day == was or day == swapped(was)):
            return r["merged_into"] or r["id"]
    return None


def _correct(conn: sqlite3.Connection, iid: int, it: dict[str, Any], actor: str) -> list[str]:
    """
    Take over a corrected date or place. A candidate changes at once and its
    waiting draft goes back; a live report is only queued for a follow-up,
    because what is public changes by a volunteer's decision alone.
    """
    inc = conn.execute("SELECT review, occurred_on, place FROM incidents WHERE id = ?", (iid,)).fetchone()
    new = {"occurred_on": it["date"] if valid_date(it.get("date")) else None, "place": it.get("place")}
    new = {k: v for k, v in new.items() if v and v != inc[k]}
    if not new:
        return []
    note = "Corrected: " + ", ".join(f"{k} {inc[k]} -> {v}" for k, v in new.items())
    if inc["review"] == "candidate":
        for k, v in new.items():
            conn.execute(f"UPDATE incidents SET {k} = ? WHERE id = ?", (v, iid))
    elif inc["review"] == "sources_checked":
        conn.execute("UPDATE incidents SET checked_at = 0 WHERE id = ?", (iid,))
    conn.execute("UPDATE incident_drafts SET state = 'returned' WHERE incident_id = ? AND role = 'investigator'"
                 f" AND state IN {_WAITING}", (iid,))
    _log(conn, iid, actor, "return", note)
    return sorted(new)


def _matches(conn: sqlite3.Connection, snap: list[dict[str, Any]], iid: int, it: dict[str, Any]) -> list[dict[str, Any]]:
    """Incidents this could already be: near in date, and alike in place or words."""
    f = features(it["title"], it.get("summary"), None, it.get("place"))
    town = _fold((it.get("place") or "").split(",")[0]).strip()
    # A chunk may have day and month mixed up, so both readings are tried.
    days = [_ts_of(d) for d in (it.get("date"), swapped(it.get("date"))) if valid_date(d)]
    # The answer goes to an agent, so a person's own words stay out of it.
    pool = [(x["id"], x["title"], x["place"], x["ts"]) for x in snap if not x["raw"]]
    pool += [(r["id"], r["title"], r["place"], _ts_of(r["occurred_on"]) if r["occurred_on"] else None)
             for r in conn.execute("SELECT id, title, place, occurred_on FROM incidents WHERE review = 'candidate'"
                                   " AND merged_into IS NULL AND id != ?", (iid,))]
    scored = []
    for xid, title, place, xts in pool:
        if days and xts is not None and min(abs(d - xts) for d in days) > 7 * 86400:
            continue
        g = features(title or "", None, None, place)
        shared = len(set(f["w"]) & set(g["w"]))
        other = _fold((place or "").split(",")[0]).strip()
        near = bool(town and other and (town == other or other in town or town in other))
        score = shared + 3 * near + 2 * len(set(f["t"]) & set(g["t"])) + len(set(f["a"]) & set(g["a"]))
        if score >= 5 or (shared >= 4):
            scored.append((score, xid, title, place))
    scored.sort(key=lambda s: (-s[0], s[1]))
    return [{"incident_id": i, "title": t, "place": p, "score": s} for s, i, t, p in scored[:5]]


def valid_date(s: Any) -> bool:
    if not isinstance(s, str) or not re.fullmatch(r"\d{4}(?:-\d{2}(?:-\d{2})?)?", s):
        return False
    try:
        y, m, d = ([int(p) for p in s.split("-")] + [1, 1])[:3]
        return 1945 <= y and date(y, m, d) <= date.today()
    except ValueError:
        return False


CLAIM_S = 45 * 60
FOLLOWUP_AFTER_S = 14 * 86400
_WAITING = "('open', 'ready')"


def claim(agent: str, role: str, n: int) -> list[dict[str, Any]]:
    """
    Hand out up to `n` tasks and lease them, so parallel agents never take the
    same one. Researchers go first: they search the web for everything about one
    incident, candidates before the most-covered leads. Investigators write up
    what was researched;
    checkers get open drafts, never one they wrote themselves; follow-ups get
    the published report that was checked longest ago.
    """
    now = int(time.time())
    out: list[dict[str, Any]] = []
    snap = {x["id"]: x for x in snapshot(False)}
    with db._conn() as conn:
        conn.execute("BEGIN IMMEDIATE")
        if role == "checker":
            ids = [(r["incident_id"], r["id"], r["payload"]) for r in conn.execute(
                "SELECT d.id, d.incident_id, d.payload FROM incident_drafts d JOIN incidents i ON i.id = d.incident_id"
                " WHERE d.role = 'investigator' AND d.state = 'open' AND d.agent != ? AND i.claimed_until < ?"
                " AND NOT EXISTS (SELECT 1 FROM incident_drafts c WHERE c.draft_id = d.id)"
                " ORDER BY d.id LIMIT ?", (agent, now, n))]
            for iid, did, payload in ids:
                out.append({"incident_id": iid, "draft_id": did, "draft": json.loads(payload),
                            "research": _research(conn, iid, did)})
        elif role == "followup":
            for r in conn.execute(
                    "SELECT id, title, category, occurred_on, place, report FROM incidents"
                    " WHERE review = 'sources_checked' AND merged_into IS NULL AND claimed_until < ? AND checked_at < ?"
                    f" AND id NOT IN (SELECT incident_id FROM incident_drafts WHERE role = 'investigator' AND state IN {_WAITING})"
                    " ORDER BY checked_at LIMIT ?", (now, now - FOLLOWUP_AFTER_S, n)).fetchall():
                sources = [dict(x) for x in conn.execute(
                    "SELECT url, publisher, title, published_on, supports FROM incident_sources WHERE incident_id = ?"
                    " ORDER BY id", (r["id"],))]
                out.append({"incident_id": r["id"], "published": {
                    **{k: r[k] for k in ("title", "category", "occurred_on", "place")}, **json.loads(r["report"]),
                    "sources": sources}, "returned_because": _last_note(conn, r["id"])})
        else:
            done = {r["incident_id"] for r in conn.execute(
                "SELECT DISTINCT incident_id FROM incident_drafts WHERE role = 'researcher'")}
            busy = {r["id"] for r in conn.execute(
                "SELECT id FROM incidents WHERE claimed_until >= ? OR review NOT IN ('lead', 'candidate')"
                " OR merged_into IS NOT NULL OR id IN"
                " (SELECT incident_id FROM incident_drafts WHERE role = 'investigator'"
                " AND state IN ('open', 'ready', 'refused'))", (now,))}
            cands = [r["id"] for r in conn.execute(
                "SELECT id FROM incidents WHERE review = 'candidate' ORDER BY id") if r["id"] not in busy]
            ranked = sorted((x for x in snap.values() if x["review"] == "lead" and x["id"] not in busy and not x["raw"]
                             and not x["unread"] and x["verdict"] != "not" and x["category"] != "far_right_mention"), key=lambda x: (-x["n_leads"], -x["ts"]))
            todo = [i for i in cands + [x["id"] for x in ranked] if (i in done) == (role == "investigator")]
            for iid in todo[:n]:
                given = conn.execute("SELECT given FROM chunk_items WHERE incident_id = ?"
                                     " ORDER BY created_at DESC, rowid DESC", (iid,)).fetchone()
                leads = [dict(r) for r in conn.execute(
                    # A person's report only once a reviewer has rewritten it.
                    "SELECT source, title, url, CASE WHEN source = 'user' THEN body END AS text FROM reports"
                    " WHERE incident_id = ? AND status = 'unverified'"
                    " AND (source != 'user' OR rewritten_at IS NOT NULL) ORDER BY id LIMIT 12", (iid,))]
                out.append({"incident_id": iid, "given": json.loads(given["given"]) if given else None,
                            "leads": leads, "research": _research(conn, iid), "returned_because": _last_note(conn, iid)})
        conn.executemany("UPDATE incidents SET claimed_until = ?, claimed_by = ? WHERE id = ?",
                         [(now + CLAIM_S, agent, t["incident_id"]) for t in out])
    return out


_handed: dict[int, float] = {}      # incident -> until when an agent has it for sorting
_pinning: dict[int, float] = {}     # the same, for looking up the exact spot
SORT_LEASE_S = 1800


def to_sort(n: int, context: bool = False) -> list[dict[str, Any]]:
    """The next collected posts nobody has judged yet, with their text. Never what
    a person filed. The catch-all category only with `context`."""
    now = time.time()
    snap = snapshot(False)
    with _cache_lock:
        for i in [i for i, until in _handed.items() if until < now]:
            del _handed[i]
        open_ = [x for x in snap if x["verdict"] is None and x["review"] == "lead" and not x["user_filed"]
                 and (context or x["category"] != "far_right_mention") and x["id"] not in _handed]
        # Those without a place first: they are off the page until judged.
        ids = [x["id"] for x in sorted(open_, key=lambda x: x["lat"] is not None)][:n]
        _handed.update({i: now + SORT_LEASE_S for i in ids})
    out = []
    with db._conn() as conn:
        for i in ids:
            posts = [dict(r) for r in conn.execute(
                "SELECT source, title, substr(body, 1, 600) AS text, category, place, url FROM reports"
                f" WHERE incident_id = ? AND source != 'user' AND {_PUBLIC} ORDER BY id LIMIT 3", (i,))]
            out.append({"incident_id": i, "posts": posts})
    return out


def sort_leads(verdicts: dict[int, str], actor: str, overwrite: bool = False) -> int:
    """Store judgements. An agent's first one stays; the gate may overwrite it."""
    now, n = int(time.time()), 0
    with db._conn() as conn:
        # A lease is left to run out, not dropped here: a batch picked from a list
        # built a moment ago would otherwise hand the same posts out again.
        for iid, verdict in verdicts.items():
            n += conn.execute(
                "INSERT INTO incident_sorting (incident_id, verdict, actor, at)"
                " SELECT id, ?, ?, ? FROM incidents WHERE id = ? ON CONFLICT(incident_id) DO "
                + ("UPDATE SET verdict = excluded.verdict, actor = excluded.actor, at = excluded.at"
                   if overwrite else "NOTHING"), (verdict, actor, now, iid)).rowcount
    return n


def listed_leads(after: int = 0, n: int = 500) -> list[dict[str, Any]]:
    """Unchecked incidents the research page lists, each with its first post, in
    id order. The gate reads these to find entries that are the same event."""
    pick = sorted((x for x in snapshot(False) if x["review"] == "lead" and not x["user_filed"]
                   and x["id"] > after and is_real(x)), key=lambda x: x["id"])[:n]
    with db._conn() as conn:
        merged = {r["id"]: r["merged_into"] for r in conn.execute(
            "SELECT id, merged_into FROM incidents WHERE merged_into IS NOT NULL")}
        posts: dict[int, sqlite3.Row] = {}
        wanted = {x["id"] for x in pick}
        for r in conn.execute("SELECT incident_id, title, substr(body, 1, 300) AS text, url FROM reports"
                              f" WHERE incident_id IS NOT NULL AND source != 'user' AND {_PUBLIC} ORDER BY id"):
            root = _root(r["incident_id"], merged)
            if root in wanted:
                posts.setdefault(root, r)
    return [{"incident_id": x["id"], "date": x["date"], "place": x["place"], "category": x["category"],
             "links": x["n_leads"], **{k: posts[x["id"]][k] for k in ("title", "text", "url")}}
            for x in pick if x["id"] in posts]


def unpinned(n: int) -> list[dict[str, Any]]:
    """Collected incidents whose exact spot nobody has looked up yet, newest
    first. Never what a person filed, never sexual violence or harassment."""
    now = time.time()
    snap = snapshot(False)
    with db._conn() as conn:
        looked = {r[0] for r in conn.execute(
            "SELECT incident_id FROM incident_pins UNION SELECT incident_id FROM incident_drafts"
            " WHERE role = 'investigator'")}
    with _cache_lock:
        for i in [i for i, until in _pinning.items() if until < now]:
            del _pinning[i]
        pick = [x for x in snap if can_pin(x) and x["id"] not in looked and x["id"] not in _pinning][:n]
        _pinning.update({x["id"]: now + SORT_LEASE_S for x in pick})
    with db._conn() as conn:
        merged = {r["id"]: r["merged_into"] for r in conn.execute(
            "SELECT id, merged_into FROM incidents WHERE merged_into IS NOT NULL")}
        out = []
        for x in pick:
            ids = [x["id"], *(i for i in merged if _root(i, merged) == x["id"])]
            posts = [dict(r) for r in conn.execute(
                "SELECT title, substr(body, 1, 600) AS text, url FROM reports WHERE source != 'user'"
                f" AND incident_id IN ({','.join('?' for _ in ids)}) AND {_PUBLIC} ORDER BY id LIMIT 4", ids)]
            out.append({"incident_id": x["id"], "date": x["date"], "place": x["place"],
                        "category": x["category"], "posts": posts})
    return out


def has_draft(incident_id: int) -> bool:
    with db._conn() as conn:
        return conn.execute("SELECT 1 FROM incident_drafts WHERE incident_id = ? AND role = 'investigator'",
                            (incident_id,)).fetchone() is not None


def can_pin(x: dict[str, Any]) -> bool:
    return bool(x["review"] == "lead" and not x["user_filed"] and not x["unread"] and x["verdict"] != "not"
                and x["category"] != "far_right_mention"
                and not any(security.is_sensitive(c) for c in x["categories"]))


def store_pin(incident_id: int, actor: str, place: Optional[str] = None, spot: Optional[tuple[float, float]] = None,
              exact: bool = False, url: Optional[str] = None) -> None:
    with db._conn() as conn:
        conn.execute("INSERT OR REPLACE INTO incident_pins (incident_id, place, lat, lon, exact, source_url, actor, at)"
                     " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                     (incident_id, place if spot else None, spot[0] if spot else None, spot[1] if spot else None,
                      int(exact and bool(spot)), url, actor, int(time.time())))
        _log(conn, incident_id, actor, "pin", place if spot else "no exact place")


def _last_note(conn: sqlite3.Connection, incident_id: int) -> Optional[str]:
    """Why the last draft came back, or what was corrected since."""
    r = conn.execute("SELECT detail FROM incident_log WHERE incident_id = ? AND action IN ('return', 'comment')"
                     " ORDER BY id DESC LIMIT 1", (incident_id,)).fetchone()
    return r["detail"] if r else None


def _research(conn: sqlite3.Connection, incident_id: int, before: Optional[int] = None) -> Optional[dict[str, Any]]:
    """The newest web research on an incident, or the one a draft (`before`) was
    written from: that is what was checked, so later research must not slip in."""
    r = conn.execute("SELECT payload FROM incident_drafts WHERE incident_id = ? AND role = 'researcher'"
                     " AND (? IS NULL OR id < ?) ORDER BY id DESC LIMIT 1", (incident_id, before, before)).fetchone()
    return json.loads(r["payload"]) if r else None


class GateError(ValueError):
    pass


def add_draft(incident_id: int, agent: str, role: str, payload: dict[str, Any],
              draft_id: Optional[int] = None, verdict: Optional[str] = None) -> int:
    with db._conn() as conn:
        inc = conn.execute("SELECT review, merged_into FROM incidents WHERE id = ?", (incident_id,)).fetchone()
        if inc is None:
            raise LookupError("no such incident")
        if inc["merged_into"] or inc["review"] == "rejected":
            raise GateError("incident is closed")
        if role == "investigator" and _research(conn, incident_id) is None:
            raise GateError("research the incident first")
        if role == "checker":
            d = conn.execute("SELECT agent FROM incident_drafts WHERE id = ? AND incident_id = ?"
                             " AND role = 'investigator'", (draft_id, incident_id)).fetchone()
            if d is None:
                raise GateError("a check must name a draft of this incident")
            if d["agent"] == agent:
                raise GateError("a draft cannot be checked by the agent that wrote it")
        did = conn.execute(
            "INSERT INTO incident_drafts (incident_id, role, agent, draft_id, verdict, payload, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (incident_id, role, agent, draft_id, verdict, json.dumps(payload, ensure_ascii=False),
             int(time.time()))).lastrowid
        conn.execute("UPDATE incidents SET claimed_until = 0, claimed_by = NULL WHERE id = ?", (incident_id,))
        _log(conn, incident_id, agent, f"draft:{role}", verdict or "")
        return did


def drafts(state: str) -> list[dict[str, Any]]:
    """Drafts at the gate ('open') or with the volunteers ('ready'), each with
    the checker's findings and what was said about earlier versions."""
    with db._conn() as conn:
        rows = [dict(r) for r in conn.execute(
            "SELECT * FROM incident_drafts WHERE role = 'investigator' AND state = ? ORDER BY id", (state,))]
        for r in rows:
            r["payload"] = json.loads(r["payload"])
            r["checks"] = [{"agent": c["agent"], "verdict": c["verdict"], **json.loads(c["payload"])}
                           for c in conn.execute("SELECT * FROM incident_drafts WHERE draft_id = ? ORDER BY id", (r["id"],))]
            r["comments"] = [dict(c) for c in conn.execute(
                "SELECT detail AS text, at FROM incident_log WHERE incident_id = ? AND action IN ('return', 'comment', 'pass')"
                " AND detail != '' ORDER BY id", (r["incident_id"],))]
            r["research"] = _research(conn, r["incident_id"], r["id"])
            r["live"] = conn.execute("SELECT review FROM incidents WHERE id = ?",
                                     (r["incident_id"],)).fetchone()["review"] == "sources_checked"
    return rows


def _draft_of(conn: sqlite3.Connection, incident_id: int, draft_id: int, state: str) -> dict[str, Any]:
    d = conn.execute("SELECT payload, state FROM incident_drafts WHERE id = ? AND incident_id = ?"
                     " AND role = 'investigator'", (draft_id, incident_id)).fetchone()
    inc = conn.execute("SELECT review, merged_into FROM incidents WHERE id = ?", (incident_id,)).fetchone()
    if d is None or inc is None:
        raise LookupError("no such draft")
    if d["state"] != state or inc["merged_into"] or inc["review"] == "rejected":
        raise GateError(f"draft is {d['state']}, or its incident is closed")
    return json.loads(d["payload"])


def pass_gate(incident_id: int, draft_id: int, actor: str, note: str = "") -> None:
    """The quality gate is satisfied: hand the draft to the volunteers. The
    source rule is enforced here. Nothing becomes public."""
    with db._conn() as conn:
        conn.execute("BEGIN IMMEDIATE")
        p = _draft_of(conn, incident_id, draft_id, "open")
        check = conn.execute("SELECT verdict, payload FROM incident_drafts WHERE draft_id = ? ORDER BY id DESC LIMIT 1",
                             (draft_id,)).fetchone()
        if check is None or check["verdict"] != "supported":
            raise GateError("needs a separate check that supports it")
        if not json.loads(check["payload"]).get("names_ok"):
            raise GateError("the check found a private person's name")
        hosts = {url_key(s["url"]).split("/")[0] for s in p["sources"]}
        need = 2 if p.get("serious") else 1
        if len(hosts) < need:
            raise GateError(f"needs {need} source(s) from different publishers, has {len(hosts)}")
        # An older draft of the same incident must not be approvable after this one.
        conn.execute("UPDATE incident_drafts SET state = 'returned' WHERE incident_id = ? AND state = 'ready'",
                     (incident_id,))
        conn.execute("UPDATE incident_drafts SET state = 'ready' WHERE id = ?", (draft_id,))
        _log(conn, incident_id, actor, "pass", note)


def approve(incident_id: int, draft_id: int, actor: str) -> None:
    """A volunteer publishes a draft as the NVS report."""
    with db._conn() as conn:
        conn.execute("BEGIN IMMEDIATE")
        p = _draft_of(conn, incident_id, draft_id, "ready")
        conn.execute(
            "UPDATE incidents SET review = 'sources_checked', title = ?, category = ?, occurred_on = ?, place = ?,"
            " lat = ?, lon = ?, report = ?, checked_at = ?, claimed_until = 0 WHERE id = ?",
            (p["title"], p["category"], p["occurred_on"], p["place"], p.get("lat"), p.get("lon"),
             json.dumps({k: p.get(k) for k in ("summary", "targeted", "outcome", "unknowns", "serious",
                                              "private_place", "town_only")},
                        ensure_ascii=False), int(time.time()), incident_id))
        conn.execute("DELETE FROM incident_sources WHERE incident_id = ?", (incident_id,))
        conn.executemany(
            "INSERT OR IGNORE INTO incident_sources (incident_id, url, url_key, publisher, title, published_on, supports)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            [(incident_id, s["url"], url_key(s["url"]), s.get("publisher"), s.get("title"), s.get("published_on"),
              s.get("supports")) for s in p["sources"]])
        # Every other page the research found about it is listed too, as a mention.
        found = (_research(conn, incident_id, draft_id) or {}).get("findings", [])
        conn.executemany(
            "INSERT OR IGNORE INTO incident_sources (incident_id, url, url_key, publisher, title, published_on)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            [(incident_id, f["url"], url_key(f["url"]), f.get("publisher"), f.get("title"), f.get("published_on"))
             for f in found if f["same_incident"]])
        conn.execute("UPDATE incident_drafts SET state = 'approved' WHERE id = ?", (draft_id,))
        _log(conn, incident_id, actor, "approve", str(draft_id))


def refuse(incident_id: int, draft_id: int, actor: str, note: str = "") -> None:
    """A volunteer says no. The draft is never published and the agents do not
    take the incident again. What was public before stays as it was."""
    with db._conn() as conn:
        conn.execute("BEGIN IMMEDIATE")
        _draft_of(conn, incident_id, draft_id, "ready")
        conn.execute("UPDATE incident_drafts SET state = 'refused' WHERE id = ?", (draft_id,))
        _log(conn, incident_id, actor, "refuse", note)


def send_back(incident_id: int, draft_id: int, actor: str, note: str, *states: str) -> None:
    """Back to the agents with a comment, from the gate or from a volunteer.
    The gate may also call back a draft it already passed on (`states`), as
    long as no volunteer has decided on it."""
    with db._conn() as conn:
        conn.execute("BEGIN IMMEDIATE")
        now = conn.execute("SELECT state FROM incident_drafts WHERE id = ?", (draft_id,)).fetchone()
        _draft_of(conn, incident_id, draft_id, now["state"] if now and now["state"] in states else states[0])
        conn.execute("UPDATE incident_drafts SET state = 'returned' WHERE id = ?", (draft_id,))
        _log(conn, incident_id, actor, "comment" if states == ("ready",) else "return", note)


def reject(incident_id: int, actor: str, note: str = "") -> None:
    """Hide an incident. Its leads stay stored; `restore` brings it back."""
    with db._conn() as conn:
        row = conn.execute("SELECT review FROM incidents WHERE id = ?", (incident_id,)).fetchone()
        if row is None:
            raise LookupError("no such incident")
        conn.execute("UPDATE incidents SET review = 'rejected' WHERE id = ?", (incident_id,))
        conn.execute("UPDATE incident_drafts SET state = 'rejected' WHERE incident_id = ?"
                     f" AND state IN {_WAITING}", (incident_id,))
        _log(conn, incident_id, actor, "reject", json.dumps({"was": row["review"], "note": note}))


def restore(incident_id: int, actor: str) -> None:
    """Undo a reject, a refusal or a merge."""
    with db._conn() as conn:
        row = conn.execute("SELECT review, merged_into, report, origin FROM incidents WHERE id = ?", (incident_id,)).fetchone()
        if row is None:
            raise LookupError("no such incident")
        review = row["review"]
        if review == "rejected":
            review = "sources_checked" if row["report"] else "candidate" if row["origin"] == "chunk" else "lead"
        conn.execute("UPDATE incidents SET merged_into = NULL, review = ? WHERE id = ?", (review, incident_id))
        conn.execute("UPDATE incident_drafts SET state = 'returned' WHERE incident_id = ? AND state = 'refused'",
                     (incident_id,))
        _log(conn, incident_id, actor, "restore", str(row["merged_into"] or ""))


def split(incident_id: int, report_id: int, actor: str, note: str = "") -> int:
    """Give one post that was grouped wrongly its own entry. Returns its id.
    Undone by merging the two."""
    with db._conn() as conn:
        conn.execute("BEGIN IMMEDIATE")
        merged = {r["id"]: r["merged_into"] for r in conn.execute(
            "SELECT id, merged_into FROM incidents WHERE merged_into IS NOT NULL")}
        r = conn.execute("SELECT source, title, body, url, place, incident_id, COALESCE(occurred_at, created_at) AS ts"
                         " FROM reports WHERE id = ?", (report_id,)).fetchone()
        if r is None or r["incident_id"] is None or _root(r["incident_id"], merged) != _root(incident_id, merged):
            raise LookupError("no such post in this incident")
        members = [i for i in {r["incident_id"], _root(incident_id, merged), *merged}
                   if _root(i, merged) == _root(incident_id, merged)]
        marks = ",".join("?" for _ in members)
        if conn.execute(f"SELECT COUNT(*) FROM reports WHERE incident_id IN ({marks})", members).fetchone()[0] < 2:
            raise GateError("it is the only post of this incident")
        f = features(r["title"], r["body"], r["url"], r["place"])
        new = conn.execute("INSERT INTO incidents (place, group_key, first_seen, last_seen, created_at)"
                           " VALUES (?, ?, ?, ?, ?)",
                           (r["place"], json.dumps(f), r["ts"], r["ts"], int(time.time()))).lastrowid
        conn.execute("UPDATE reports SET incident_id = ? WHERE id = ?", (new, report_id))
        _log(conn, _root(incident_id, merged), actor, "split", json.dumps({"report": report_id, "to": new, "note": note}))
    return new


def merge(incident_id: int, into: int, actor: str, note: str = "") -> None:
    """Point one incident at another. Refuses loops and closed targets."""
    with db._conn() as conn:
        conn.execute("BEGIN IMMEDIATE")
        merged = {r["id"]: r["merged_into"] for r in conn.execute(
            "SELECT id, merged_into FROM incidents WHERE merged_into IS NOT NULL")}
        into = _root(into, merged)
        rows = {r["id"]: r for r in conn.execute("SELECT id, review FROM incidents WHERE id IN (?, ?)", (incident_id, into))}
        if len(rows) != 2:
            raise LookupError("both incidents must exist and differ")
        if incident_id in merged or rows[into]["review"] == "rejected":
            raise GateError("incident is already merged, or the target is rejected")
        conn.execute("UPDATE incidents SET merged_into = ? WHERE id = ?", (into, incident_id))
        conn.execute("UPDATE incident_drafts SET state = 'rejected' WHERE incident_id = ? AND state = 'open'", (incident_id,))
        _log(conn, incident_id, actor, "merge", f"{into} {note}")
