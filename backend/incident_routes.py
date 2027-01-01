"""
HTTP routes for incidents: the public pages, the volunteers, the agents, the gate.

Three separate keys, each off until set, so holding one never grants another:
  DXMAP_AGENT_TOKEN    /api/agent/*  queue, candidates, drafts. Cannot publish.
  DXMAP_GATE_TOKEN     /api/gate/*   pass to the volunteers, return, reject, merge,
                                     restore. Cannot publish.
  DXMAP_SERVICE_TOKEN  (app.py)      volunteer verdicts, "Human verified".
A draft goes live only when a signed-in volunteer approves it
(/api/admin/incidents/*). Nothing here can set human_verified.
"""
from __future__ import annotations

import csv
import functools
import io
import os
import re
from typing import Any, Callable, Literal, Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field, field_validator

import auth
import geolocate
import incidents
import security

AGENT_TOKEN = os.environ.get("DXMAP_AGENT_TOKEN", "").strip()
GATE_TOKEN = os.environ.get("DXMAP_GATE_TOKEN", "").strip()

MAP_LIMIT = 20_000      # pins on the map; the all-incidents page has the rest
CSV_LIMIT = 50_000
_NAME = r"^[a-z0-9][a-z0-9_.\-]{1,39}$"


def _check(request: Request, given: str, expected: str, what: str) -> None:
    if not expected:
        raise HTTPException(status_code=503, detail=f"{what} access is not configured")
    if not security.token_equal(given, expected):
        security.enforce(request, f"{what}-bad-token", [(10, 60)])
        raise HTTPException(status_code=401, detail="Bad token")


def require_agent(request: Request, x_agent_token: str = Header(default=""),
                  x_agent_name: str = Header(default="")) -> str:
    _check(request, x_agent_token, AGENT_TOKEN, "agent")
    if not re.fullmatch(_NAME, x_agent_name):
        raise HTTPException(status_code=422, detail="X-Agent-Name: 2 to 40 of a-z 0-9 _ . -")
    return f"agent:{x_agent_name}"


def require_gate(request: Request, x_gate_token: str = Header(default="")) -> str:
    # The same value for both keys would let an agent approve its own draft.
    if GATE_TOKEN and GATE_TOKEN == AGENT_TOKEN:
        raise HTTPException(status_code=503, detail="gate and agent tokens must differ")
    _check(request, x_gate_token, GATE_TOKEN, "gate")
    return "gate"


class Candidate(BaseModel):
    title: str = Field(min_length=5, max_length=300)
    date: str | None = Field(default=None, max_length=40)       # as given, may be vague
    place: str | None = Field(default=None, max_length=200)
    summary: str | None = Field(default=None, max_length=1500)
    kind: str | None = Field(default=None, max_length=100)
    links: list[str] = Field(default_factory=list, max_length=5)
    note: str | None = Field(default=None, max_length=400)      # what the chunk reader was unsure about
    corrects: int | None = None                                 # incident this item corrects


class Chunk(BaseModel):
    chunk: str = Field(min_length=1, max_length=120)
    items: list[Candidate] = Field(min_length=1, max_length=20)


class Source(BaseModel):
    url: str = Field(max_length=1000, pattern=r"^https?://[^\s/]+\.[^\s]+$")
    publisher: str = Field(min_length=2, max_length=120)
    title: str = Field(min_length=3, max_length=300)
    published_on: str | None = None
    supports: str = Field(min_length=3, max_length=400)

    @field_validator("published_on")
    @classmethod
    def _date(cls, v: str | None) -> str | None:
        if v and not incidents.valid_date(v):
            raise ValueError("use YYYY-MM-DD, YYYY-MM or YYYY")
        return v or None


class Draft(BaseModel):
    title: str = Field(min_length=10, max_length=200)
    summary: str = Field(min_length=40, max_length=3000)
    occurred_on: str
    place: str = Field(min_length=2, max_length=200)
    lat: float | None = Field(default=None, ge=-90, le=90)
    lon: float | None = Field(default=None, ge=-180, le=180)
    category: str = Field(max_length=120)
    targeted: str = Field(min_length=2, max_length=300)
    outcome: str = Field(min_length=2, max_length=600)
    unknowns: list[str] = Field(default_factory=list, max_length=12)
    # A home, a shelter or asylum housing: shown at district level only.
    private_place: bool
    # Deaths, physical attacks, attack plans, arson: two publishers needed.
    serious: bool
    sources: list[Source] = Field(min_length=1, max_length=12)

    @field_validator("occurred_on")
    @classmethod
    def _date(cls, v: str) -> str:
        if not incidents.valid_date(v):
            raise ValueError("use YYYY-MM-DD, YYYY-MM or YYYY, not in the future")
        return v


class DraftBody(BaseModel):
    incident_id: int
    draft: Draft


class Finding(BaseModel):
    url: str = Field(max_length=1000, pattern=r"^https?://[^\s/]+\.[^\s]+$")
    publisher: str = Field(min_length=2, max_length=120)
    title: str = Field(min_length=3, max_length=300)
    published_on: str | None = None
    language: str | None = Field(default=None, max_length=8)
    says: str = Field(min_length=3, max_length=800)
    # False: a page worth knowing (background, a similar case) that is not about this event.
    same_incident: bool

    _date = field_validator("published_on")(Source._date.__func__)


class Research(BaseModel):
    """Everything one researcher found on the open web about one incident."""
    searches: list[str] = Field(min_length=3, max_length=40)     # the queries, so the search can be judged
    findings: list[Finding] = Field(default_factory=list, max_length=40)
    disagreements: list[str] = Field(default_factory=list, max_length=12)
    not_found: list[str] = Field(default_factory=list, max_length=12)
    possible_duplicates: list[int] = Field(default_factory=list, max_length=10)


class ResearchBody(BaseModel):
    incident_id: int
    research: Research


class CheckBody(BaseModel):
    incident_id: int
    draft_id: int
    verdict: Literal["supported", "not_supported"]
    notes: str = Field(min_length=10, max_length=3000)
    opened: list[str] = Field(min_length=1, max_length=12)
    # Read the draft, the source titles and the research findings: nobody is
    # named except public figures in their public role, and organisations.
    names_ok: bool


class Judged(BaseModel):
    incident_id: int
    verdict: Literal["real", "not", "unsure"]


class SortBody(BaseModel):
    items: list[Judged] = Field(min_length=1, max_length=200)


class GateBody(BaseModel):
    action: Literal["pass", "return", "reject", "merge", "restore", "split"]
    draft_id: int | None = None
    into: int | None = None
    report_id: int | None = None      # split: the post that gets its own entry
    note: str = Field(default="", max_length=1000)


class VolunteerBody(BaseModel):
    draft_id: int
    action: Literal["approve", "refuse", "comment"]
    names_ok: bool = False      # the volunteer looked: no private person is named
    note: str = Field(default="", max_length=1000)


class Pin(BaseModel):
    incident_id: int
    place: str | None = Field(default=None, max_length=200)   # "Street or venue, Town, CC"; none published: leave out
    url: str | None = Field(default=None, max_length=500)     # the page that says so
    private: bool = False                                     # a home or a shelter


class PinBody(BaseModel):
    items: list[Pin] = Field(min_length=1, max_length=20)


@functools.lru_cache(maxsize=8192)
def _area_only(place: str) -> bool:
    parts = [x.strip() for x in place.split(",") if x.strip()]
    if len(parts) == 1 and (parts[0] == "Palestine" or geolocate._written_country(["", parts[0]])):
        return True                 # a bare country name, also outside the old gazetteer
    return geolocate.names_only_a_region(place)


def make_router(public_point: Callable, strip_handles: Callable, normalise_categories: Callable) -> APIRouter:
    r = APIRouter()

    def is_reviewer(user: Optional[dict]) -> bool:
        return bool(user and user["role"] in ("VERIFIER", "ADMIN"))

    def view(x: dict[str, Any], reviewer: bool) -> dict[str, Any]:
        """An incident as this visitor may see it."""
        y = {k: v for k, v in x.items() if k not in ("own_location", "show_exact", "user_filed", "private_place", "raw", "verdict")}
        # A collected lead is placed at the centre of the town its text names.
        y["town_centre"] = x.get("town_only", not x["own_location"]) and not x["user_filed"] and x["lat"] is not None
        # A pin in the middle of a country or state stands for the whole of it.
        y["area_only"] = bool(y["town_centre"] and x["place"] and _area_only(x["place"]))
        y.pop("town_only", None)
        # One person told us and nothing else mentions it: the map draws it as an account.
        y["account"] = bool(x["user_filed"] and not x["raw"] and not x.get("n_sources"))
        if reviewer:
            return y
        y["title"] = strip_handles(x["title"])
        if x["user_filed"]:
            # Same rounding as the report feed: a filing time must not be
            # matchable to one logged request.
            y["ts"] -= y["ts"] % 900
            y["created_at"] -= y["created_at"] % 900
        if x["lat"] is not None and x["lon"] is not None:
            # Keyed on the report whose point this is, as in /api/reports. An
            # investigated location has its own key space (negative).
            key = -x["id"] if x["own_location"] else x["report_id"]
            # A group is sensitive as soon as one of its categories is.
            cat = x["category"] if x["review"] == "human" else ",".join(x["categories"])
            y["lat"], y["lon"], y["fuzzed"] = public_point(
                key, cat, x["lat"], x["lon"], filed=x["user_filed"] and not x["own_location"],
                asked_exact=x["show_exact"] and x["review"] == "human", private_place=x["private_place"])
        return y

    def cached(request: Request, response: Response, tag: str) -> bool:
        """ETag on the change counter: the map's minute poll costs nothing when
        nothing changed. True means answer 304."""
        etag = f'W/"{tag}"'
        response.headers["ETag"] = etag
        response.headers["Cache-Control"] = "private, no-cache"
        response.headers["Vary"] = "Cookie"
        return request.headers.get("if-none-match") == etag

    def filters(
        q: str = Query(default="", max_length=120), category: str = Query(default="", max_length=60),
        country: str = Query(default="", max_length=2), review: Literal["", "lead", "sources", "human"] = "",
        date_from: str = Query(default="", max_length=10, pattern=r"^(\d{4}(-\d{2}){0,2})?$"),
        date_to: str = Query(default="", max_length=10, pattern=r"^(\d{4}(-\d{2}){0,2})?$"),
        context: bool = False, placed: Literal["", "yes", "no"] = "",
    ) -> dict[str, Any]:
        return dict(q=q, category=category, country=country.upper(), review=review,
                    date_from=date_from, date_to=date_to, context=context, placed=placed)

    # ---- public ---------------------------------------------------------- #

    @r.get("/api/incidents/map")
    def incident_map(request: Request, response: Response, context: bool = False,
                     user: dict | None = Depends(auth.get_current_user)):
        """Pins for the map: every checked incident plus the newest open leads."""
        security.enforce(request, "incidents-map", [(300, 60)])
        reviewer = is_reviewer(user)
        # Read before the data it labels: a change in between only costs a refetch.
        if cached(request, response, f"m{incidents.revision()}-{int(reviewer)}{int(context)}"):
            return Response(status_code=304, headers=dict(response.headers))
        placed = incidents.query(incidents.snapshot(reviewer), context=context, placed="yes")
        checked = [x for x in placed if x["review"] != "lead"]
        leads = [x for x in placed if x["review"] == "lead"][:max(0, MAP_LIMIT - len(checked))]
        shown = sorted(checked + leads, key=lambda x: (x["ts"], x["id"]), reverse=True)
        drop = ("categories", "lead_sources", "country", "status")
        pins = [{k: v for k, v in view(x, reviewer).items() if k not in drop} for x in shown]
        for p in pins:
            if len(p["title"]) > 160:       # whole posts as titles were most of the download
                p["title"] = p["title"][:157].rstrip() + "…"
        return {"total": len(placed), "incidents": pins}

    @r.get("/api/incidents")
    def incident_list(request: Request, f: dict = Depends(filters),
                      page: int = Query(default=1, ge=1), per_page: int = Query(default=25, ge=1, le=100),
                      sort: Literal["date", "coverage"] = "date",
                      user: dict | None = Depends(auth.get_current_user)):
        security.enforce(request, "incidents-list", [(120, 60)])
        reviewer = is_reviewer(user)
        items = incidents.query(filter(incidents.is_real, incidents.snapshot(reviewer)), **f)
        if sort == "coverage":
            items = sorted(items, key=lambda x: (-(x["n_leads"] + x["n_sources"]), -x["ts"]))
        start = (page - 1) * per_page
        return {"total": len(items), "page": page, "per_page": per_page,
                "incidents": [view(x, reviewer) for x in items[start:start + per_page]]}

    @r.get("/api/incidents/stats")
    def incident_stats(request: Request, f: dict = Depends(filters)):
        """Numbers behind the charts. Always the public set, for everyone."""
        security.enforce(request, "incidents-stats", [(120, 60)])
        snap = [x for x in incidents.snapshot(False) if incidents.is_real(x)]
        countries = sorted({x["country"] for x in snap if x["country"]})
        return {**incidents.stats(incidents.query(snap, **f)), "countries": countries, "all_total": len(snap)}

    @r.get("/api/incidents/export.csv")
    def incident_csv(request: Request, f: dict = Depends(filters)):
        security.enforce(request, "incidents-csv", [(6, 60), (40, 3600)])
        cols = ["id", "date", "date_basis", "title", "category", "place", "country", "review", "n_leads",
                "n_sources", "has_report", "lat", "lon", "unread"]
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(cols + ["url"])
        for x in incidents.query(filter(incidents.is_real, incidents.snapshot(False)), **f)[:CSV_LIMIT]:
            y = view(x, False)
            w.writerow([_cell(y[c]) for c in cols] + [f"{str(request.base_url).rstrip('/')}/incidents/{x['id']}"])
        return Response("\ufeff" + buf.getvalue(), media_type="text/csv; charset=utf-8",
                        # Cloudflare keeps .csv files for hours unless told not to, and
                        # an incident hidden today must not stay downloadable.
                        headers={"Content-Disposition": 'attachment; filename="dx-map-incidents.csv"',
                                 "Cache-Control": "private, no-store"})

    @r.get("/api/incidents/{incident_id}")
    def incident_file(incident_id: int, request: Request, user: dict | None = Depends(auth.get_current_user)):
        security.enforce(request, "incident-file", [(120, 60)])
        reviewer = is_reviewer(user)
        x = incidents.public_file(incident_id, reviewer)
        if x is None:
            raise HTTPException(status_code=404, detail="Incident not found")
        y = view(x, reviewer)
        if not reviewer:
            for lead in y["leads"]:
                for k in ("title", "body", "reason", "evidence", "impact"):
                    if k in lead:
                        lead[k] = strip_handles(lead[k])
                if lead["source"] == "user":
                    lead["created_at"] -= lead["created_at"] % 900
        for lead in y["leads"]:
            lead["human_verified"] = bool(lead["human_verified"])
        return y

    # ---- volunteers -------------------------------------------------------- #

    @r.get("/api/admin/incidents/review")
    def volunteer_queue(_: dict = Depends(auth.require_role("ADMIN", "VERIFIER"))):
        """Investigated incidents waiting for a volunteer's decision."""
        return {"drafts": incidents.drafts("ready")}

    @r.post("/api/admin/incidents/{incident_id}/review")
    def volunteer_decide(incident_id: int, body: VolunteerBody,
                         user: dict = Depends(auth.require_role("ADMIN", "VERIFIER"))):
        """Approve puts it live, refuse ends it, a comment sends it back to the agents."""
        note = body.note.strip()
        if body.action == "approve":
            if not body.names_ok:
                raise HTTPException(status_code=422, detail="confirm that no private person is named")
            _run(incidents.approve, incident_id, body.draft_id, user["email"])
        elif body.action == "refuse":
            _run(incidents.refuse, incident_id, body.draft_id, user["email"], note)
        else:
            if len(note) < 3:
                raise HTTPException(status_code=422, detail="write a comment")
            _run(incidents.send_back, incident_id, body.draft_id, user["email"], note, "ready")
        return {"id": incident_id, "action": body.action}

    @r.post("/api/admin/incidents/{incident_id}/{action}")
    def moderate_incident(incident_id: int, action: Literal["reject", "restore"],
                          user: dict = Depends(auth.require_role("ADMIN", "VERIFIER"))):
        """Take a whole group off the map, or bring it back."""
        try:
            (incidents.reject if action == "reject" else incidents.restore)(incident_id, user["email"])
        except LookupError as e:
            raise HTTPException(status_code=404, detail=str(e))
        return {"id": incident_id, "action": action}

    # ---- agents ------------------------------------------------------------ #

    @r.post("/api/agent/candidates", status_code=201)
    def agent_candidates(body: Chunk, who: str = Depends(require_agent)):
        return {"items": incidents.add_candidates(body.chunk, [i.model_dump() for i in body.items], who)}

    @r.post("/api/agent/tasks")
    def agent_tasks(role: Literal["researcher", "investigator", "checker", "followup"] = "researcher",
                    n: int = Query(default=1, ge=1, le=10), who: str = Depends(require_agent)):
        """Lease tasks for 45 minutes. POST, because taking a task changes it."""
        return {"tasks": incidents.claim(who, role, n)}

    @r.post("/api/agent/research", status_code=201)
    def agent_research(body: ResearchBody, who: str = Depends(require_agent)):
        """The deep web search that comes before a write-up."""
        d = body.research.model_dump()
        for f in d["findings"]:
            f["title"], f["says"] = strip_handles(f["title"]), strip_handles(f["says"])
        return {"research_id": _run(incidents.add_draft, body.incident_id, who, "researcher", d)}

    @r.post("/api/agent/drafts", status_code=201)
    def agent_draft(body: DraftBody, who: str = Depends(require_agent)):
        d = body.draft.model_dump()
        try:
            d["category"] = normalise_categories(d["category"])
        except ValueError as e:
            raise HTTPException(status_code=422, detail=str(e))
        if d["category"] in ("far_right_mention", "user_report"):
            raise HTTPException(status_code=422, detail="an investigated incident needs a specific category")
        # An article cannot come out before the event it reports. The usual cause
        # is a date like 12.09. read as December 9.
        when = d["occurred_on"]
        for s in d["sources"]:
            pub = s["published_on"]
            if pub and pub[:len(when)] < when[:len(pub)]:
                hint = incidents.swapped(when)
                raise HTTPException(status_code=422, detail=f"occurred_on {when} is after {s['url']} was published ({pub})"
                                    + (f"; day and month mixed up? {hint}" if hint else ""))
        if d["lat"] is None or d["lon"] is None:
            try:
                d.update(pin(d["place"], d["category"], d["private_place"]))
            except ValueError as e:
                raise HTTPException(status_code=422, detail=str(e))
        if d["lat"] is not None and d["private_place"]:
            d["lat"], d["lon"] = geolocate.coarsen(d["lat"], d["lon"])  # the address is not even stored
        for k in ("title", "summary", "targeted", "outcome"):
            d[k] = strip_handles(d[k])
        # With the pin, so the agent can see where the written place landed.
        return {"draft_id": _run(incidents.add_draft, body.incident_id, who, "investigator", d),
                "lat": d["lat"], "lon": d["lon"]}

    @r.post("/api/agent/checks", status_code=201)
    def agent_check(body: CheckBody, who: str = Depends(require_agent)):
        return {"check_id": _run(incidents.add_draft, body.incident_id, who, "checker",
                                 {"notes": body.notes, "opened": body.opened, "names_ok": body.names_ok}, body.draft_id, body.verdict)}

    @r.get("/api/agent/sorting")
    def agent_to_sort(n: int = Query(default=40, ge=1, le=100), context: bool = False,
                      _: str = Depends(require_agent)):
        """Collected posts to judge: a real incident or not?"""
        return {"items": incidents.to_sort(n, context)}

    @r.post("/api/agent/sorting", status_code=201)
    def agent_sort(body: SortBody, who: str = Depends(require_agent)):
        return {"stored": incidents.sort_leads({i.incident_id: i.verdict for i in body.items}, who)}

    @r.get("/api/agent/pins")
    def agent_to_pin(n: int = Query(default=10, ge=1, le=40), _: str = Depends(require_agent)):
        """Collected incidents whose exact spot is still to be looked up."""
        return {"items": incidents.unpinned(n)}

    @r.post("/api/agent/pins", status_code=201)
    def agent_pin(body: PinBody, who: str = Depends(require_agent)):
        by_id = {x["id"]: x for x in incidents.snapshot(False)}
        return {"results": [{"incident_id": p.incident_id, "result": _look_up(by_id.get(p.incident_id), p, who)}
                            for p in body.items]}

    # ---- the gate ---------------------------------------------------------- #

    @r.get("/api/gate/drafts")
    def gate_drafts(_: str = Depends(require_gate)):
        return {"drafts": incidents.drafts("open")}

    @r.get("/api/gate/leads")
    def gate_leads(after: int = 0, n: int = Query(default=500, ge=1, le=1000), _: str = Depends(require_gate)):
        """What the research page lists unchecked, to find repeats of one event."""
        return {"items": incidents.listed_leads(after, n)}

    @r.post("/api/gate/sorting", status_code=201)
    def gate_sort(body: SortBody, who: str = Depends(require_gate)):
        """Correct an agent's judgement."""
        return {"stored": incidents.sort_leads({i.incident_id: i.verdict for i in body.items}, who, True)}

    @r.post("/api/gate/incidents/{incident_id}")
    def gate_decide(incident_id: int, body: GateBody, who: str = Depends(require_gate)):
        if body.action in ("pass", "return") and body.draft_id is None:
            raise HTTPException(status_code=422, detail="draft_id is required")
        if body.action == "merge" and body.into is None:
            raise HTTPException(status_code=422, detail="into is required")
        if body.action == "split":
            if body.report_id is None:
                raise HTTPException(status_code=422, detail="report_id is required")
            return {"id": incident_id, "action": "split",
                    "new_id": _run(incidents.split, incident_id, body.report_id, who, body.note)}
        if body.action == "pass":
            _run(incidents.pass_gate, incident_id, body.draft_id, who, body.note)
        elif body.action == "return":
            _run(incidents.send_back, incident_id, body.draft_id, who, body.note, "open", "ready")
        elif body.action == "reject":
            _run(incidents.reject, incident_id, who, body.note)
        elif body.action == "merge":
            _run(incidents.merge, incident_id, body.into, who, body.note)
        else:
            _run(incidents.restore, incident_id, who)
        return {"id": incident_id, "action": body.action}

    return r


def _look_up(x: Optional[dict], p: Pin, who: str) -> str:
    """Place one incident as exactly as its sources allow: exact | town | none |
    refused. The stored spot comes from the geocoder, never from the agent."""
    if x is None or not incidents.can_pin(x) or incidents.has_draft(x["id"]):
        return "refused"
    if p.private or not p.place:
        incidents.store_pin(p.incident_id, who)
        return "none"
    if not (p.url or "").startswith(("https://", "http://")):
        return "refused"
    # Never a house number: the street is as close as a pin goes.
    first, sep, rest = p.place.partition(",")
    first = re.sub(r"^\d+[a-z]?\s+|\s+\d+[a-z]?$", "", first.strip(), flags=re.I)
    place = first + sep + rest
    town = geolocate.town_of(rest.strip() or place)
    town_alone = False
    if town is None or geolocate._is_coarse(town):
        # "Town, CC": the first part is the town and only the country follows.
        town = geolocate.town_of(place)
        town_alone = town is not None and not geolocate._is_coarse(town) and not geolocate._STREET.search(first)
        if not town_alone:
            town = None
    if town is None:
        incidents.store_pin(p.incident_id, who, url=p.url)
        return "none"
    spot = None if town_alone else (geolocate.street_in_town(place, town) or geolocate.venue_in_town(place, town))
    if spot:
        incidents.store_pin(p.incident_id, who, place, spot, True, p.url)
        return "exact"
    # No street or building found. A town still beats a pin in the middle of a country.
    if x["lat"] is None or (x["place"] and _area_only(x["place"])):
        written = place if town_alone else rest.strip()
        incidents.store_pin(p.incident_id, who, written, (town[0], town[1]), False, p.url)
        return "town"
    incidents.store_pin(p.incident_id, who, url=p.url)
    return "none"


def pin(place: str, category: str, private: bool) -> dict[str, Any]:
    """Coordinates for a written place: the street if it names one, else the
    centre of the town (`town_only`). ValueError when only the state is found
    although a town is named: that pin would stand in the middle of the state,
    up to hundreds of kilometres away, and look like the town."""
    us = geolocate.us_town_and_state(place)
    if us:
        hit = geolocate.in_us_state(*us)
        if hit is None:     # a same-named town in another state must not get the pin
            raise ValueError(f"{us[0]} could not be found in {us[1]} just now. Give lat and lon, or try again")
    else:
        # town_of also asks Nominatim for a village the offline table lacks.
        hit = geolocate.town_of(place)
    if hit is None:
        return {"lat": None, "lon": None, "town_only": True}
    if geolocate._is_coarse(hit):
        if not geolocate.names_only_a_region(place):
            raise ValueError(f"only {hit[2]} was found for this place. Write it as 'Town, State, DE',"
                             " give lat and lon, or name only the state")
    elif not private and not security.is_sensitive(category):
        # A named building too (a mosque, a shop); never a school, which points
        # to children.
        spot = geolocate.street_in_town(place, hit) or geolocate.venue_in_town(
            place, hit, frozenset({"school", "kindergarten", "childcare"}))
        if spot:
            return {"lat": spot[0], "lon": spot[1], "town_only": False}
    return {"lat": hit[0], "lon": hit[1], "town_only": True}


def _run(fn: Callable, *args: Any) -> Any:
    try:
        return fn(*args)
    except LookupError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except incidents.GateError as e:
        raise HTTPException(status_code=409, detail=str(e))


def _cell(v: Any) -> Any:
    """Spreadsheet programs run a cell that starts like a formula."""
    if isinstance(v, str) and v[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + v
    return v
