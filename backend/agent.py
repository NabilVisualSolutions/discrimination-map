"""
Discrimination Map — the scraping agent.

Runs as an asyncio background task inside the FastAPI process. On each heartbeat
it polls every enabled source, geolocates what it finds, and persists new
reports. Sources are pluggable adapters; each is health-tracked so one failing
source can't take down the loop.

Source status (verified from a datacenter IP, which your VPS is):
  - Bluesky  : WORKING, no key. Public app-view searchPosts endpoint.
  - Mastodon : WORKING, no key. Public hashtag timelines across instances.
  - Reddit   : KEY-ACTIVATED. Anonymous .json is IP-blocked on cloud hosts;
               set REDDIT_CLIENT_ID/REDDIT_CLIENT_SECRET for the free OAuth API.
  - YouTube  : KEY-ACTIVATED. Set a free YOUTUBE_API_KEY.
  - X/Twitter, Instagram, TikTok : STUBBED. No free official API; scraping them
    breaks ToS and is fragile. They log a clear reason instead of pretending.

The two working sources need no configuration, so the prototype produces real,
mapped reports the moment it boots.
"""
from __future__ import annotations

import asyncio
import hashlib
import html
import os
import re
import time
from typing import Any, Callable, Optional

import httpx

import db
import geolocate
import incidents
import lawref
import rssfeeds

def redact_secrets(text: str) -> str:
    """
    Redacts common secrets from a string that might contain URLs or credentials.
    Replaces parameters matching key/api_key/apikey/token/secret/access_token
    with a placeholder, e.g., 'param=value' -> 'param=REDACTED'.
    """
    # Regex captures the key (group 1) and the value (group 2)
    # It targets parameters that look like standard query params in a URL.
    pattern = r"(\b(?:key|api_key|apikey|token|secret|access_token)\b)=([^&\s\"']+)"
    text = re.sub(pattern, r"\1=REDACTED", text)
    # JSON-style "token": "..." and header-style values.
    text = re.sub(r'(?i)("(?:key|api_key|apikey|token|secret|access_token|authorization)"\s*:\s*")[^"]+', r"\1REDACTED", text)
    text = re.sub(r"(?i)\b(authorization|x-api-key)\s*:\s*(?:bearer\s+)?[^\s,;]+", r"\1: REDACTED", text)
    return text


HEARTBEAT_SECONDS = int(os.environ.get("DXMAP_HEARTBEAT_SECONDS", "60"))  # 1 min
USER_AGENT = os.environ.get("DXMAP_USER_AGENT", "dxmap-agent (+https://map.nabilvs.com)")

# Worldwide, multilingual. Event/incident-shaped far-right + racist-attack
# terms so the scraper pulls attacks wherever they are reported, not only
# Germany. German is one region among many here. Override with DXMAP_TERMS
# (comma-separated) to retune. Every non-English term also needs a matching
# word in lawref's per-language lists, or classify() will (rightly) drop it.
SEARCH_TERMS = [t.strip() for t in os.environ.get(
    "DXMAP_TERMS",
    # English / international
    "far-right attack,far right attack,neo-Nazi attack,white supremacist attack,"
    "racist attack,racially motivated attack,xenophobic attack,hate crime attack,"
    "mosque attack,synagogue attack,antisemitic attack,islamophobic attack,"
    "anti-Muslim attack,anti-Asian attack,racist graffiti,swastika graffiti,"
    "mosque vandalised,synagogue vandalised,racially abused,"
    "migrant shelter arson,refugee shelter attack,asylum centre arson,"
    "right-wing extremist violence,right-wing terror,neo-Nazi march,"
    # German
    "Neonazi,Rechtsextremismus,Naziaufmarsch,rechte Gewalt,Hakenkreuz,"
    "Volksverhetzung,rechtsextremer Angriff,Brandanschlag Geflüchtete,"
    "Reichsbürger,rassistischer Angriff,Anschlag Moschee,"
    # French
    "attaque raciste,violence d'extrême droite,attaque néonazie,ratonnade,"
    "attaque antisémite,attaque islamophobe,croix gammée tags,"
    # Spanish / Portuguese / Italian
    "ataque racista,ataque de extrema derecha,agresión racista,ataque xenófobo,"
    "ataque antisemita,injúria racial,ataque neonazista,"
    "attacco razzista,violenza neofascista,aggressione razzista,"
    # Dutch / Turkish / Russian / Arabic / Polish / Hindi
    "racistische aanval,extreemrechts geweld,ırkçı saldırı,nefret suçu,"
    "расистское нападение,нападение неонацистов,اعتداء عنصري,جريمة كراهية,"
    "atak rasistowski,नस्लीय हमला,"
    # More of Europe: sv / da / no / fi / cs / sk / hu / ro / el / bg / hr-sr / sl / uk
    "rasistiskt angrepp,hatbrott,racistisk overfald,rasistisk angrep,rasistinen hyökkäys,"
    "rasistický útok,rasszista támadás,atac rasist,"
    "ρατσιστική επίθεση,расистко нападение,rasistički napad,rasistični napad,"
    "расистський напад"
).split(",") if t.strip()]

# Mastodon: (instance -> hashtags). Every instance below answered the public
# tag-timeline API without a login when tested on 2026-10-21 (docs/FEEDS.md has
# the log); instances that demand a login (mstdn.social, sueden.social,
# troet.cafe, chaos.social, todon.eu, mastodon.green, mastodon.uy,
# anarchism.space) or timed out (mastodon.cloud) were left out. Language-specific
# tags sit on instances where that language is spoken. DXMAP_MASTODON_INSTANCES
# and/or DXMAP_MASTODON_TAGS (comma-separated) override this with the old
# every-instance-times-every-tag behaviour.
_INTL_TAGS = ("racism,antisemitism,islamophobia,hatecrime,xenophobia,neonazi,farright,"
              "whitesupremacy,rassismus,rechtsextremismus,racisme,extremedroite,racismo,razzismo")
MASTODON_PLAN: dict[str, list[str]] = {
    "mastodon.social": _INTL_TAGS.split(","),
    "mastodon.online": ["racism", "hatecrime"],
    "mas.to": ["racism", "hatecrime"],
    "mastodon.world": ["racism"],
    "mastodon.ie": ["racism"],
    "kolektiva.social": ["racism"],
    "norden.social": ["Rechtsextremismus", "Naziaufmarsch", "Nazis", "KeinenMeterDenNazis"],
    "nrw.social": ["Rechtsextremismus", "Naziaufmarsch", "Nazis", "KeinenMeterDenNazis"],
    "social.tchncs.de": ["rassismus", "rechtsextremismus", "nazis"],
    "mamot.fr": ["racisme", "extremedroite", "antisemitisme", "islamophobie"],
    "piaille.fr": ["racisme", "extremedroite"],
    "masto.es": ["racismo", "extremaderecha", "xenofobia"],
    "mastodon.com.br": ["racismo", "extremadireita"],
    "mastodon.nl": ["racisme", "extreemrechts"],
    "mastodon.uno": ["razzismo", "neofascismo"],
}
_MASTO_INST_ENV = os.environ.get("DXMAP_MASTODON_INSTANCES", "").strip()
_MASTO_TAG_ENV = os.environ.get("DXMAP_MASTODON_TAGS", "").strip()
MASTODON_INSTANCES = [i.strip() for i in (_MASTO_INST_ENV or ",".join(MASTODON_PLAN)).split(",") if i.strip()]
MASTODON_TAGS = [t.strip() for t in (_MASTO_TAG_ENV or "Rechtsextremismus,Naziaufmarsch,Nazis,KeinenMeterDenNazis").split(",") if t.strip()]
if not (_MASTO_INST_ENV or _MASTO_TAG_ENV):
    MASTODON_JOBS = [(i, t) for i, tags in MASTODON_PLAN.items() for t in tags]
else:
    MASTODON_JOBS = [(i, t) for i in MASTODON_INSTANCES for t in MASTODON_TAGS]

YOUTUBE_API_KEY = os.environ.get("YOUTUBE_API_KEY", "").strip()
REDDIT_CLIENT_ID = os.environ.get("REDDIT_CLIENT_ID", "").strip()
REDDIT_CLIENT_SECRET = os.environ.get("REDDIT_CLIENT_SECRET", "").strip()

# Network geocodes (Nominatim) allowed per heartbeat — keeps us within its
# ~1 req/s policy and bounds beat duration.
GEOCODE_BUDGET = int(os.environ.get("DXMAP_GEOCODE_BUDGET", "6"))

STATE: dict[str, Any] = {
    "started_at": None, "last_beat": None, "beat_count": 0,
    "next_beat_in": HEARTBEAT_SECONDS,
    "source_last_run": {},
}

_TAG_RE = re.compile(r"<[^>]+>")


def _strip_html(s: str) -> str:
    return _TAG_RE.sub("", s or "").strip()


# --------------------------------------------------------------------------- #
# Source adapters -> list of {external_id, title, body, url, category}         #
# --------------------------------------------------------------------------- #

async def _bsky_term(client: httpx.AsyncClient, term: str) -> list[dict[str, Any]]:
    """One Bluesky search query -> normalized items. Failures return []."""
    try:
        resp = await client.get(
            "https://api.bsky.app/xrpc/app.bsky.feed.searchPosts",
            params={"q": term, "limit": 25, "sort": "latest"},
            headers={"User-Agent": USER_AGENT})
        resp.raise_for_status()
    except Exception:
        return []
    out = []
    for p in resp.json().get("posts", []):
        uri = p.get("uri", "")
        text = (p.get("record", {}) or {}).get("text", "")
        parts = uri.split("/")
        web = (f"https://bsky.app/profile/{parts[2]}/post/{parts[-1]}"
               if len(parts) >= 5 else "")
        out.append({
            "external_id": f"bsky_{parts[-1]}" if parts else None,
            "title": text[:300] or "(no text)",
            "body": text[:1000], "url": web, "category": term,
        })
    return out


async def source_bluesky(client: httpx.AsyncClient) -> list[dict[str, Any]]:
    """Search recent Bluesky posts for each event term, in parallel. No key."""
    batches = await asyncio.gather(*[_bsky_term(client, t) for t in SEARCH_TERMS])
    return [item for batch in batches for item in batch]


async def _masto_tag(client: httpx.AsyncClient, inst: str, tag: str) -> list[dict[str, Any]]:
    """One instance+tag timeline -> normalized items. Failures return []."""
    try:
        resp = await client.get(
            f"https://{inst}/api/v1/timelines/tag/{tag}",
            params={"limit": 12}, headers={"User-Agent": USER_AGENT})
        resp.raise_for_status()
    except Exception:
        return []  # one instance/tag down shouldn't sink the source
    out = []
    for p in resp.json():
        text = _strip_html(p.get("content", ""))
        out.append({
            "external_id": f"masto_{p.get('id')}",
            "title": text[:300] or "(no text)",
            "body": text[:1000], "url": p.get("url", ""), "category": f"#{tag}",
        })
    return out


async def source_mastodon(client: httpx.AsyncClient) -> list[dict[str, Any]]:
    """Pull public hashtag timelines across instances, in parallel. No key."""
    # At most two requests in flight per instance: be a polite guest.
    gates: dict[str, asyncio.Semaphore] = {}

    async def one(inst: str, tag: str) -> list[dict[str, Any]]:
        async with gates.setdefault(inst, asyncio.Semaphore(2)):
            return await _masto_tag(client, inst, tag)

    batches = await asyncio.gather(*[one(i, t) for i, t in MASTODON_JOBS])
    return [item for batch in batches for item in batch]


async def source_reddit(client: httpx.AsyncClient) -> list[dict[str, Any]]:
    """Reddit via the free OAuth API. Requires a registered script app."""
    if not (REDDIT_CLIENT_ID and REDDIT_CLIENT_SECRET):
        raise RuntimeError("Reddit disabled — set REDDIT_CLIENT_ID/SECRET (free OAuth app)")
    auth = httpx.BasicAuth(REDDIT_CLIENT_ID, REDDIT_CLIENT_SECRET)
    tok = await client.post("https://www.reddit.com/api/v1/access_token",
                            data={"grant_type": "client_credentials"},
                            auth=auth, headers={"User-Agent": USER_AGENT})
    tok.raise_for_status()
    headers = {"Authorization": f"bearer {tok.json()['access_token']}",
               "User-Agent": USER_AGENT}
    items = []
    for sub in ("news", "worldnews", "weather"):
        r = await client.get(f"https://oauth.reddit.com/r/{sub}/new",
                             params={"limit": 15}, headers=headers)
        r.raise_for_status()
        for child in r.json().get("data", {}).get("children", []):
            d = child.get("data", {})
            items.append({
                "external_id": f"reddit_{d.get('id')}",
                "title": d.get("title", "")[:300],
                "body": (d.get("selftext") or "")[:1000],
                "url": "https://reddit.com" + d.get("permalink", ""),
                "category": sub,
            })
    return items


# YouTube: the free quota is 10,000 units a day and one search costs 100, so
# about 100 searches a day. The source runs every 30 minutes (48 runs) with
# two searches each, rotating through SEARCH_TERMS a few terms at a time.
YOUTUBE_EVERY_S = int(os.environ.get("DXMAP_YOUTUBE_EVERY_S", "1800"))
YOUTUBE_QUERIES_PER_RUN = int(os.environ.get("DXMAP_YOUTUBE_QUERIES_PER_RUN", "2"))
YOUTUBE_TERMS_PER_QUERY = 5
YOUTUBE_LOOKBACK_S = 3 * 86400


def _youtube_batches() -> list[str]:
    terms = SEARCH_TERMS
    return [" | ".join(f'"{t}"' for t in terms[i:i + YOUTUBE_TERMS_PER_QUERY])
            for i in range(0, len(terms), YOUTUBE_TERMS_PER_QUERY)]


async def source_youtube(client: httpx.AsyncClient) -> list[dict[str, Any]]:
    """Recent YouTube uploads matching event terms. Requires a free key.

    The key goes in a header, never in the URL, so it cannot end up in an
    error message, a log line or the public source health."""
    if not YOUTUBE_API_KEY:
        raise RuntimeError("YouTube disabled — set a free YOUTUBE_API_KEY")
    batches = _youtube_batches()
    start = STATE.get("youtube_next", 0) % len(batches)
    picked = [batches[(start + k) % len(batches)] for k in range(min(YOUTUBE_QUERIES_PER_RUN, len(batches)))]
    STATE["youtube_next"] = start + len(picked)
    after = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - YOUTUBE_LOOKBACK_S))
    items: list[dict[str, Any]] = []
    for q in picked:
        resp = await client.get(
            "https://www.googleapis.com/youtube/v3/search",
            params={"part": "snippet", "type": "video", "order": "date", "q": q,
                    "maxResults": 25, "publishedAfter": after},
            headers={"X-Goog-Api-Key": YOUTUBE_API_KEY, "User-Agent": USER_AGENT})
        resp.raise_for_status()
        for it in resp.json().get("items", []):
            sn, vid = it.get("snippet", {}), it.get("id", {}).get("videoId")
            if not vid:
                continue
            items.append({
                "external_id": f"youtube_{vid}",
                "title": html.unescape(sn.get("title", ""))[:300],
                "body": html.unescape(sn.get("description") or "")[:1000],
                "url": f"https://youtube.com/watch?v={vid}", "category": "youtube",
            })
    return items


# --------------------------------------------------------------------------- #
# News + encyclopaedia sources (no key)                                        #
# --------------------------------------------------------------------------- #

# Off by default since 2026-11: search hits and category sweeps return topic
# articles ("Racism in Germany", a 1945 air raid), not incidents. Set
# DXMAP_WIKIPEDIA=1 to turn it back on.
WIKIPEDIA_ENABLED = os.environ.get("DXMAP_WIKIPEDIA", "0") == "1"
GDELT_ENABLED = os.environ.get("DXMAP_GDELT", "1") != "0"

# Wikipedia: free-text searches plus category sweeps. Categories are the
# high-signal part — each member is an article about one specific attack,
# usually naming the town and the victim, which classify()/geocode can use.
WIKI_SEARCH = [t.strip() for t in os.environ.get(
    "DXMAP_WIKI_TERMS",
    # worldwide, English
    "racist attack,racially motivated killing,far-right terrorist attack,"
    "white supremacist attack,neo-Nazi murder,hate crime murder,mosque shooting,"
    "synagogue shooting,anti-migrant violence,person of colour killed,"
    # German
    "rassistischer Angriff,rechtsextremer Mord,rassistischer Mordanschlag,"
    "Todesopfer rechtsextremer Gewalt,Brandanschlag Asylbewerberheim,"
    # French / Spanish
    "attaque raciste,crime raciste,ataque racista,violencia de extrema derecha"
).split(",") if t.strip()]
WIKI_CATEGORIES = [c.strip() for c in os.environ.get(
    "DXMAP_WIKI_CATEGORIES",
    "en:Category:Racially motivated violence,"
    "en:Category:Far-right terrorism,"
    "en:Category:Racist murders,"
    "en:Category:Hate crimes,"
    "de:Kategorie:Rassistisch motivierte Gewalt,"
    "de:Kategorie:Rechtsextremes Attentat"
).split(",") if c.strip()]


def _wiki_item(lang: str, title: str, snippet: str) -> dict[str, Any]:
    slug = title.replace(" ", "_")
    return {
        "external_id": f"wiki_{lang}_{slug}"[:120],
        "title": title[:300],
        "body": (_strip_html(snippet) or title)[:1000],
        "url": f"https://{lang}.wikipedia.org/wiki/{slug}",
        "category": "wikipedia",
    }


async def source_wikipedia(client: httpx.AsyncClient) -> list[dict[str, Any]]:
    """MediaWiki API — free-text search + category members on de/en Wikipedia."""
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for term in WIKI_SEARCH:
        lang = "en" if term.isascii() else "de"
        try:
            r = await client.get(
                f"https://{lang}.wikipedia.org/w/api.php",
                params={"action": "query", "list": "search", "srsearch": term,
                        "srlimit": 15, "srnamespace": 0, "format": "json"},
                headers={"User-Agent": USER_AGENT})
            r.raise_for_status()
            for hit in r.json().get("query", {}).get("search", []):
                key = f"{lang}:{hit['title']}"
                if key in seen:
                    continue
                seen.add(key)
                out.append(_wiki_item(lang, hit["title"], hit.get("snippet", "")))
        except Exception:
            continue
    for spec in WIKI_CATEGORIES:
        lang, _, cat = spec.partition(":")
        if not cat:
            continue
        try:
            r = await client.get(
                f"https://{lang}.wikipedia.org/w/api.php",
                params={"action": "query", "list": "categorymembers", "cmtitle": cat,
                        "cmlimit": 40, "cmtype": "page", "format": "json"},
                headers={"User-Agent": USER_AGENT})
            r.raise_for_status()
            for m in r.json().get("query", {}).get("categorymembers", []):
                key = f"{lang}:{m['title']}"
                if key in seen:
                    continue
                seen.add(key)
                out.append(_wiki_item(lang, m["title"], m["title"]))
        except Exception:
            continue
    return out


# GDELT DOC 2.1 — global news index, no key. Rolling recent window per beat;
# the DB accumulates coverage over time. Coordinates come from the downstream
# geocode pass on the headline.
#
# GDELT allows one request every 5 seconds per address and answers 429 beyond
# that. The old loop fired ten queries back to back, so most of them were
# refused and silently swallowed. Now: queries are spaced GDELT_SPACING_S apart
# and each beat runs only GDELT_PER_BEAT of them, rotating through the whole
# list, so the full set is covered every few beats without hammering the API.
#
# The default set is worldwide: English phrases without any country filter,
# plus the same idea in the source languages (`sourcelang:`), German being one
# region among the rest. Override with DXMAP_GDELT_QUERIES (";"-separated).
GDELT_QUERIES = [q.strip() for q in os.environ.get(
    "DXMAP_GDELT_QUERIES",
    # English, no country restriction
    '"racist attack";"far-right attack";"neo-Nazi attack";"white supremacist attack";'
    '"racially motivated attack";"refugee shelter arson";"person of colour attacked";'
    '"asylum seeker attacked";"mosque attack";"antisemitic attack";"synagogue vandalised";'
    '"anti-Muslim attack";"hate crime" sourcelang:english;'
    # other languages, one region each
    '"rassistischer Angriff" sourcelang:german;"Brandanschlag" "Geflüchtete" sourcelang:german;'
    '"attaque raciste" sourcelang:french;"attaque antisémite" sourcelang:french;'
    '"ataque racista" sourcelang:spanish;"agresión racista" sourcelang:spanish;'
    '"ataque racista" sourcelang:portuguese;"injúria racial" sourcelang:portuguese;'
    '"attacco razzista" sourcelang:italian;"racistische aanval" sourcelang:dutch;'
    '"ırkçı saldırı" sourcelang:turkish;"расистское нападение" sourcelang:russian;'
    '"اعتداء عنصري" sourcelang:arabic;"नस्लीय हमला" sourcelang:hindi;'
    # more of Europe
    '"atak rasistowski" sourcelang:polish;"rasistiskt" sourcelang:swedish;'
    '"racistisk" sourcelang:danish;"rasistinen" sourcelang:finnish;'
    '"rasistický útok" sourcelang:czech;"rasszista" sourcelang:hungarian;'
    '"atac rasist" sourcelang:romanian;"ρατσιστική επίθεση" sourcelang:greek;'
    '"rasistički napad" sourcelang:croatian;"расистський" sourcelang:ukrainian'
).split(";") if q.strip()]
GDELT_PER_BEAT = int(os.environ.get("DXMAP_GDELT_PER_BEAT", "3"))
GDELT_SPACING_S = float(os.environ.get("DXMAP_GDELT_SPACING_S", "6"))
_gdelt_cursor = 0


def _stable_id(prefix: str, url: str) -> str:
    """Same URL, same id, in every process (builtin hash() is salted per run,
    which made the old GDELT ids change on each restart)."""
    return f"{prefix}_{hashlib.sha1(url.encode()).hexdigest()[:16]}"


async def source_gdelt_news(client: httpx.AsyncClient) -> list[dict[str, Any]]:
    """Recent world news matching racist/far-right attack queries, worldwide."""
    global _gdelt_cursor
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    n = len(GDELT_QUERIES)
    if not n:
        return out
    batch = [GDELT_QUERIES[(_gdelt_cursor + i) % n] for i in range(min(GDELT_PER_BEAT, n))]
    _gdelt_cursor = (_gdelt_cursor + len(batch)) % n
    for idx, query in enumerate(batch):
        if idx:
            await asyncio.sleep(GDELT_SPACING_S)
        try:
            r = await client.get(
                "https://api.gdeltproject.org/api/v2/doc/doc",
                params={"query": query, "mode": "ArtList", "maxrecords": 50,
                        "timespan": "3d", "format": "json", "sort": "DateDesc"},
                headers={"User-Agent": USER_AGENT})
            if r.status_code == 429:
                break          # we are over the limit: stop, the next beat resumes
            r.raise_for_status()
            for a in r.json().get("articles", []):
                url = a.get("url", "")
                if not url or url in seen:
                    continue
                seen.add(url)
                out.append({
                    "external_id": _stable_id("gdelt", url),
                    "title": (a.get("title") or "")[:300],
                    "body": f"{a.get('domain', '')} · {a.get('seendate', '')}"[:1000],
                    "url": url,
                    "category": "news",
                })
        except Exception:
            continue
    return out


# --------------------------------------------------------------------------- #
# RSS / Atom incident feeds                                                    #
# --------------------------------------------------------------------------- #

RSS_ENABLED = os.environ.get("DXMAP_RSS", "1") != "0"


async def source_rss(client: httpx.AsyncClient) -> list[dict[str, Any]]:
    """Open RSS/Atom feeds from backend/feeds.json, filtered to reports of
    specific incidents and de-duplicated against what is already stored.
    See rssfeeds.py for what is (and is not) kept."""
    feeds = rssfeeds.load_feeds()
    dedupe = rssfeeds.Deduper(db.known_for_dedupe())
    sem = asyncio.Semaphore(4)

    async def one(feed: dict[str, Any]) -> list[dict[str, Any]]:
        async with sem:
            parsed = await rssfeeds.fetch_feed(client, feed)
        return rssfeeds.feed_items(feed, parsed) if parsed else []

    out: list[dict[str, Any]] = []
    for batch in await asyncio.gather(*[one(f) for f in feeds]):
        for it in batch:
            title_key = it.pop("_dedupe_title")
            hit = geolocate.from_offline(f"{it['title']} {it['body']}")
            if dedupe.seen(it["url"], title_key, it.get("occurred_at"), hit[2] if hit else None):
                continue
            dedupe.add(it["url"], title_key, it.get("occurred_at"), hit[2] if hit else None)
            out.append(it)
    return out


# Sources that must not run every beat, in seconds between runs.
SOURCE_EVERY_S: dict[str, int] = {"youtube": YOUTUBE_EVERY_S}


def build_sources() -> list[tuple[str, bool, Optional[Callable]]]:
    """Registry: (name, enabled, adapter). Disabled ones are skipped."""
    return [
        ("bluesky", True, source_bluesky),
        ("mastodon", True, source_mastodon),
        ("wikipedia", WIKIPEDIA_ENABLED, source_wikipedia),
        ("news", GDELT_ENABLED, source_gdelt_news),
        ("rss", RSS_ENABLED, source_rss),
        ("reddit", bool(REDDIT_CLIENT_ID and REDDIT_CLIENT_SECRET), source_reddit),
        ("youtube", bool(YOUTUBE_API_KEY), source_youtube),
        ("twitter", False, None),    # paid API — see PLAN.md
        ("instagram", False, None),  # no free official API
        ("tiktok", False, None),     # no free official API
    ]


# --------------------------------------------------------------------------- #
# Processing                                                                    #
# --------------------------------------------------------------------------- #

# Most new reports one source may add per heartbeat. A few dozen relevant posts
# per source per beat is normal; hundreds means someone is stuffing keywords
# into public posts to bury the review queue with planted incidents. Items over
# the cap are simply picked up on a later beat if they are still in the feed.
MAX_NEW_PER_SOURCE_PER_BEAT = int(os.environ.get("DXMAP_MAX_NEW_PER_SOURCE", "60"))


def _store_item(source: str, item: dict[str, Any]) -> Optional[tuple[int, str]]:
    return _store_item_ex(source, item)[1]


def _store_item_ex(source: str, item: dict[str, Any]) -> tuple[bool, Optional[tuple[int, str]]]:
    """
    Classify one scraped item, and persist it IF it is far-right-relevant.
    Uses only the instant offline gazetteer for location here; unlocated items
    are returned as (report_id, text) so the caller can geocode off-path.

    Every stored mark carries the four documentation fields:
      reason   = automated signal describing why it was flagged (alleged)
      evidence = the source text + link (the proof)
      law      = a POSSIBLY-applicable statute code (not a verdict)
      impact   = harm/"terror" — left for human review on scraped items
    """
    text = f"{item.get('title', '')} {item.get('body', '')}"
    verdict = lawref.classify(text)
    pre = item.get("prefilter")
    if not verdict["relevant"] and pre:
        # The adapter already vetted this as a specific hate/extremism
        # incident (RSS filter), in a language or wording lawref does not know.
        verdict = {"relevant": True, "category": pre["category"], "law_code": None,
                   "reason": pre["reason"], "indicators": []}
    if not verdict["relevant"]:
        return False, None  # keep the map focused: skip unrelated posts

    # Gazetteer is Germany-biased (its city list is heaviest there) but not
    # Germany-restricted — a global taxonomy shouldn't silently drop a real
    # geocoded hit just because it falls outside Germany.
    hit = geolocate.from_offline(text)
    lat = lon = place = None
    if hit:
        # Same ~1 km rounding as the online geocoder: the gazetteer holds
        # exact town centres and some entries are street-level.
        lat, lon = geolocate.coarsen(hit[0], hit[1])
        place = hit[2]

    evidence = item.get("url") or (item.get("title", "")[:280])
    new_id = db.insert_report(
        source=source, external_id=item.get("external_id"),
        title=item.get("title", "(untitled)"), body=item.get("body"),
        url=item.get("url"), category=verdict["category"],
        reason=verdict["reason"],
        evidence=evidence,
        law=verdict["law_code"],
        impact=None,                     # scraped: unknown until reviewed
        # status: left to insert_report's default — 'unverified' since a
        # scraped item always carries a real source `url` as evidence.
        lat=lat, lon=lon, place=place,
        occurred_at=item.get("occurred_at"), source_name=item.get("source_name"))
    if new_id is not None and hit is None:
        return True, (new_id, text)      # newly stored, awaiting geocode
    return new_id is not None, None


async def run_one_source(name: str, adapter: Callable,
                        client: httpx.AsyncClient) -> list[tuple[int, str]]:
    """
    Poll a single source and persist results with gazetteer-only geolocation.
    Heartbeat latency measures the SCRAPE only (source responsiveness), not the
    downstream geocoding. Returns the list of unlocated (id, text) to geocode.
    """
    t0 = time.time()
    try:
        raw = await adapter(client)
        fetch_ms = int((time.time() - t0) * 1000)
        pending: list[tuple[int, str]] = []
        stored = 0
        capped = False
        for it in raw:
            if stored >= MAX_NEW_PER_SOURCE_PER_BEAT:
                capped = True  # items remain in the feed that this beat skipped
                break
            was_stored, pr = _store_item_ex(name, it)
            stored += was_stored
            if pr:
                pending.append(pr)
        db.record_heartbeat(source=name, ok=True, found=len(raw),
                            latency_ms=fetch_ms,
                            detail=f"fetched={len(raw)} stored={stored} pending_geocode={len(pending)}"
                                   + (" CAPPED" if capped else ""))
        return pending
    except Exception as exc:  # isolate: one bad source must not stop others
        db.record_heartbeat(source=name, ok=False,
                            latency_ms=int((time.time() - t0) * 1000),
                            detail=redact_secrets(str(exc))[:200])
        return []


def _geocode_pending(pending: list[tuple[int, str]], budget: int) -> int:
    """
    Blocking geocode pass (runs in a worker thread). Resolves up to `budget`
    unlocated reports via Nominatim and updates them. Returns count resolved.
    """
    resolved = 0
    for report_id, text in pending:
        if resolved >= budget:
            break
        phrase = geolocate.place_phrase(text)
        hit = geolocate.from_nominatim(phrase) if phrase else None
        if hit:
            db.set_location(report_id, *hit)
            resolved += 1
    return resolved


async def heartbeat_once() -> None:
    """
    One beat: scrape all enabled sources in parallel (fast), then geocode the
    unlocated items in a worker thread so the event loop is never blocked.
    """
    async with httpx.AsyncClient(timeout=20) as client:
        now = time.time()
        due = []
        for (n, en, a) in build_sources():
            if not (en and a):
                continue
            every = SOURCE_EVERY_S.get(n, 0)
            if every and now - STATE["source_last_run"].get(n, 0) < every:
                continue  # slow source (quota): not due this beat
            STATE["source_last_run"][n] = now
            due.append((n, a))
        tasks = [run_one_source(n, a, client) for (n, a) in due]
        results = await asyncio.gather(*tasks) if tasks else []
    pending = [pr for sub in results for pr in sub]
    if pending:
        # Off the critical path; won't block other requests or the loop.
        await asyncio.to_thread(_geocode_pending, pending, GEOCODE_BUDGET)
    # After geocoding, so a lead is grouped with its place known.
    await asyncio.to_thread(incidents.assign_new)
    STATE["last_beat"] = int(time.time())
    STATE["beat_count"] += 1


async def heartbeat_loop() -> None:
    """The persistent heartbeat; never dies (per-source failures are isolated)."""
    STATE["started_at"] = int(time.time())
    while True:
        began = time.monotonic()
        try:
            await heartbeat_once()
        except Exception:
            pass
        # One beat starts every HEARTBEAT_SECONDS, however long the beat took
        # (at least a 5 s gap, so a slow beat never runs back to back).
        wait = max(5, HEARTBEAT_SECONDS - int(time.monotonic() - began))
        for remaining in range(wait, 0, -1):
            STATE["next_beat_in"] = remaining
            await asyncio.sleep(1)


if __name__ == "__main__":
    db.init_db()
    asyncio.run(heartbeat_once())
    print("Heartbeat complete:", db.stats())
