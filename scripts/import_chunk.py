#!/usr/bin/env python3
"""
Read a chunk of incidents and hand it to the map as private candidates.

    python3 scripts/import_chunk.py attacks.html              # show what was read
    python3 scripts/import_chunk.py attacks.html --send       # queue it

Understands the HTML layout with <div class="incident"> blocks, numbered or
blank-line separated text with Date / Location / Description / Link lines, CSV
with a header row, and a plain list of links. Standard library only, so an agent
can run it anywhere.

A chunk is a list of hints. Nothing in it is trusted: every item is researched
on the web, written up, checked by a second agent, passed by the quality gate
and approved by a volunteer before it is public.

Day and month are easily mixed up (12.09.2026 is 12 September, not December 9).
An ISO date that may be such a mix-up is corrected when the chunk itself proves
it (the month heading above it, or a date that has not happened yet), and
otherwise passed on with a note for the researcher.

Sending needs DXMAP_URL, DXMAP_AGENT_TOKEN and DXMAP_AGENT_NAME.
"""
from __future__ import annotations

import argparse
import csv
import html
import io
import json
import os
import re
import sys
import urllib.error
import urllib.request
from datetime import date
from html.parser import HTMLParser

BATCH = 10
_LINK = re.compile(r"https?://[^\s<>\"']+[^\s<>\"'.,;:)\]]")
_MONTHS = {m: i for i, names in enumerate((
    "january januar janvier jan", "february februar février feb", "march märz mars mar", "april avril apr",
    "may mai", "june juni juin jun", "july juli juillet jul", "august août aug", "september septembre sep sept",
    "october oktober octobre oct okt", "november novembre nov", "december dezember décembre dec dez"), 1)
    for m in names.split()}
_FIELDS = {
    "title": "title titel headline", "date": "date datum when", "place": "location place ort city stadt where",
    "summary": "description beschreibung summary details what", "kind": "type art category kategorie motive",
    "links": "link links source sources quelle quellen url",
}
_FIELD_OF = {w: f for f, ws in _FIELDS.items() for w in ws.split()}


def _iso(y: int, m: int, d: int) -> str | None:
    try:
        return date(y, m, d).isoformat()
    except ValueError:
        return None


def swap(day: str) -> str | None:
    y, m, d = (int(p) for p in day.split("-"))
    return _iso(y, d, m) if d <= 12 and d != m else None


def month_of(text: str) -> tuple[int, int] | None:
    """(year, month) for 'January 2026' or 'Late October 2026'."""
    m = re.search(r"([^\W\d_]+)\.?\s+(\d{4})", text or "")
    n = _MONTHS.get(m[1].lower()) if m else None
    return (int(m[2]), n) if n else None


def read_date(text: str | None, heading: tuple[int, int] | None = None, today: date | None = None) -> tuple[str | None, str]:
    """(date as YYYY-MM-DD or YYYY-MM or None, note for the researcher)."""
    text = (text or "").strip()
    now = (today or date.today()).isoformat()
    notes = []
    found: list[tuple[str, bool]] = []          # (date, could day and month be mixed up?)
    for m in re.finditer(r"(\d{4})-(\d{1,2})-(\d{1,2})|(\d{1,2})\.\s?(\d{1,2})\.\s?(\d{4})|(\d{1,2})/(\d{1,2})/(\d{4})", text):
        g = m.groups()
        if g[0]:
            d, unsure = _iso(int(g[0]), int(g[1]), int(g[2])), True
        elif g[3]:
            d, unsure = _iso(int(g[5]), int(g[4]), int(g[3])), False     # 12.09.2026: day first, always
        else:
            d = _iso(int(g[8]), int(g[7]), int(g[6])) or _iso(int(g[8]), int(g[6]), int(g[7]))
            unsure = True
        if d:
            found.append((d, unsure))
    if not found:
        m = re.search(r"(\d{1,2})\.?\s+([^\W\d_]+)\.?\s+(\d{4})", text) or re.search(r"([^\W\d_]+)\.?\s+(\d{1,2}),?\s+(\d{4})", text)
        if m:
            a, b = (m[1], m[2]) if m[1].isdigit() else (m[2], m[1])
            d = _iso(int(m[3]), _MONTHS.get(b.lower(), 0), int(a)) if b.lower() in _MONTHS else None
            if d:
                found.append((d, False))
    if not found:
        ym = month_of(text) or (lambda m: (int(m[1]), int(m[2])) if m and 1 <= int(m[2]) <= 12 else None)(
            re.fullmatch(r"(\d{4})-(\d{2})", text))
        if ym:
            return f"{ym[0]}-{ym[1]:02d}", f"Only the month is given: {text}"
        return None, f"Date as given: {text}" if text else "No date given"
    day, unsure = found[0]
    other = swap(day) if unsure else None
    if other:
        in_month = heading and (int(other[:4]), int(other[5:7])) == heading and (int(day[:4]), int(day[5:7])) != heading
        if in_month or (day > now >= other):
            notes.append(f"Given as {day}; day and month were mixed up"
                         + (" (see the month heading)." if in_month else " (that day has not come yet)."))
            day = other
        elif other <= now:
            notes.append(f"Check day and month: could also be {other}.")
    if day > now:
        notes.append(f"The given date {day} has not come yet.")
        day = None
    if len(found) > 1:
        notes.append("Several dates, maybe several incidents: " + text)
    elif re.search(r"\d/\d{1,2}(?!\d|/)", text) and "-" in text:
        notes.append("Night or range: " + text)
    if re.search(r"report|bericht|article|artikel|published|veröffentlicht", text, re.I):
        notes.append("This may be the date of the article, not of the incident.")
    return day, " ".join(notes)


class _Html(HTMLParser):
    """Collects <div class="incident"> blocks, with the last month heading above each."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.items: list[dict] = []
        self.heading = ""
        self.depth = 0          # div depth inside an incident; 0 = outside
        self.tag: list[str] = []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "div":
            if self.depth:
                self.depth += 1
            elif "incident" in (a.get("class") or "").split():
                self.depth = 1
                self.items.append({"title": "", "text": "", "links": [], "heading": month_of(self.heading)})
        if tag in ("h1", "h2", "h3") and not self.depth:
            self.heading = ""
        if tag == "a" and self.depth and (a.get("href") or "").startswith("http"):
            self.items[-1]["links"].append(a["href"])
        self.tag.append(tag)

    def handle_endtag(self, tag):
        if tag == "div" and self.depth:
            self.depth -= 1
            self.items[-1]["text"] += "\n"
        while self.tag and self.tag.pop() != tag:
            pass

    def handle_data(self, data):
        if not self.depth:
            if self.tag and self.tag[-1] in ("h1", "h2", "h3"):
                self.heading += data
        elif {"h3", "h4", "h5"} & set(self.tag):
            self.items[-1]["title"] += data
        else:
            self.items[-1]["text"] += data


def _fields(text: str) -> dict[str, str]:
    """'Location: X | Date: Y' or one 'Name: value' per line."""
    out: dict[str, str] = {}
    last = None
    for part in re.split(r"\s*\|\s*|\n", text):
        part = re.sub(r"^[\s*•\-–]+|[*]+", "", part).strip()
        m = re.match(r"([^\W\d_]+)(?:\s*\([^)]*\))?\s*:\s*(.*)", part)
        f = _FIELD_OF.get(m[1].lower()) if m else None
        if f:
            out[f] = (out[f] + " " + m[2]).strip() if f in out else m[2].strip()
            last = f
        elif part and last in ("summary", "links"):
            out[last] += " " + part
        elif part and "title" not in out and last is None:
            out["title"] = part
    return out


def _item(f: dict[str, str], links: list[str], heading=None, today=None) -> dict | None:
    title = re.sub(r"\s+", " ", re.sub(r"^\s*#?\d+\s*[.):]\s*", "", f.get("title") or f.get("summary") or "")).strip()
    links = list(dict.fromkeys(links + _LINK.findall(f.get("links", "") + " " + f.get("summary", ""))))
    if not title and links:
        title = f"From a link: {links[0]}"
    if len(title) < 5:
        return None
    day, note = read_date(f.get("date"), heading, today)
    out = {"title": title[:300], "date": day, "place": (f.get("place") or "")[:200] or None,
           "summary": (f.get("summary") or "")[:1500] or None, "kind": (f.get("kind") or "")[:100] or None,
           "links": [u for u in links if len(u) <= 1000][:5], "note": note[:400] or None}
    return {k: v for k, v in out.items() if v}


def read(text: str, today: date | None = None) -> list[dict]:
    text = text.lstrip("\ufeff")
    if re.search(r"<div[^>]*class=[\"'][^\"']*\bincident\b", text):
        p = _Html()
        p.feed(text)
        raw = [({**_fields(i["text"]), "title": i["title"]}, i["links"], i["heading"]) for i in p.items]
        return [x for f, l, h in raw if (x := _item(f, l, h, today))]
    text = html.unescape(html.unescape(text)).replace("\r\n", "\n")
    head = text.split("\n", 1)[0]
    cols = [_FIELD_OF.get(c.strip().strip('"').lower()) for c in re.split("[,;\t]", head)]
    if sum(c is not None for c in cols) >= 2 and ":" not in head:
        rows = csv.reader(io.StringIO(text), delimiter=next((d for d in "\t;," if d in head), ","))
        next(rows)
        return [x for r in rows if (x := _item({c: v for c, v in zip(cols, r) if c}, [], None, today))]
    lines = [ln for ln in text.split("\n") if ln.strip()]
    if lines and all(_LINK.fullmatch(ln.strip(" -*•")) for ln in lines):
        return [x for ln in lines if (x := _item({"links": ln.strip(" -*•")}, [], None, today))]
    numbered = r"(?m)^(?=[\s*#]*\d{1,3}\s*[.)]\s+\S)"
    blocks = re.split(numbered, text) if len(re.findall(numbered, text)) > 1 else re.split(r"\n\s*\n", text)
    out, heading = [], None
    for b in blocks:
        f = _fields(b)
        if set(f) <= {"title"}:             # an introduction or a month heading
            heading = month_of(b) or heading
            continue
        if x := _item(f, [], heading, today):
            out.append(x)
    return out


def send(chunk: str, items: list[dict]) -> list[dict]:
    base = os.environ["DXMAP_URL"].rstrip("/")
    done: list[dict] = []
    for i in range(0, len(items), BATCH):
        req = urllib.request.Request(
            f"{base}/api/agent/candidates", method="POST",
            data=json.dumps({"chunk": chunk, "items": items[i:i + BATCH]}).encode(),
            # Python's default client name is refused by the site's bot filter.
            headers={"User-Agent": "dxmap-agent/1.0", "Content-Type": "application/json", "X-Agent-Token": os.environ["DXMAP_AGENT_TOKEN"],
                     "X-Agent-Name": os.environ.get("DXMAP_AGENT_NAME", "importer")})
        with urllib.request.urlopen(req, timeout=60) as r:
            done += json.load(r)["items"]
    return done


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("file", help="the chunk, or - for standard input")
    ap.add_argument("--name", help="name of the chunk (default: the file name)")
    ap.add_argument("--send", action="store_true", help="queue the items on the map; without it nothing is sent")
    a = ap.parse_args()
    text = sys.stdin.read() if a.file == "-" else open(a.file, encoding="utf-8").read()
    items = read(text)
    if not items:
        print("No incidents found in this file.", file=sys.stderr)
        return 1
    if not a.send:
        print(json.dumps(items, ensure_ascii=False, indent=2))
        print(f"{len(items)} incidents read. Nothing sent; add --send to queue them.", file=sys.stderr)
        return 0
    try:
        done = send(a.name or os.path.basename(a.file), items)
    except urllib.error.HTTPError as e:
        print(f"The map refused the chunk: {e.code} {e.read().decode(errors='replace')[:500]}", file=sys.stderr)
        return 1
    print(json.dumps(done, ensure_ascii=False, indent=2))
    counts = {k: sum(d["result"] == k for d in done) for k in ("queued", "updated", "already_given")}
    print(", ".join(f"{v} {k}" for k, v in counts.items()), file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
