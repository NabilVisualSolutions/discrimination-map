"""Incidents: grouping leads, no duplicates, chunks, agents, the gate, public pages."""
import csv
import io
import os
import sys
import tempfile
import time

os.environ.setdefault("DXMAP_DB_PATH", os.path.join(tempfile.mkdtemp(), "incidents.db"))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import app as app_module  # noqa: E402
import db  # noqa: E402
import incident_routes  # noqa: E402
import incidents  # noqa: E402
import security  # noqa: E402

NOW = int(time.time())
DAY = 86400
client = TestClient(app_module.app)


@pytest.fixture(autouse=True)
def fresh(monkeypatch, tmp_path):
    """A database of its own per test, and both keys set."""
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "t.db"))
    monkeypatch.setattr(db, "_FUZZ_SECRET", bytes(range(32)))
    monkeypatch.setattr(incident_routes, "AGENT_TOKEN", "agent-key")
    monkeypatch.setattr(incident_routes, "GATE_TOKEN", "gate-key")
    monkeypatch.setattr(security, "limiter", security.RateLimiter())
    db.init_db()


_n = 0


def lead(title, place="Halle, DE", ts=NOW, url=None, source="bluesky", **kw):
    global _n
    _n += 1
    base = dict(source=source, external_id=f"x{_n}", title=title, url=url or f"https://posts.example/{_n}",
                category="violence", lat=51.48, lon=11.97, place=place, created_at=ts)
    base.update(kw)
    return db.insert_report(**base)


def group_of(rid):
    with db._conn() as c:
        return c.execute("SELECT incident_id FROM reports WHERE id = ?", (rid,)).fetchone()[0]


def listed(**params):
    return client.get("/api/incidents", params={"context": True, **params}).json()


def agent(name="hermes-1"):
    return {"X-Agent-Token": "agent-key", "X-Agent-Name": name}


GATE = {"X-Gate-Token": "gate-key"}


def draft(**kw):
    d = dict(title="Arson attack on a mosque in Halle", summary="Unknown people set fire to the door of a mosque at night. "
             "Nobody was hurt and the fire was put out.", occurred_on="2026-12-01", place="Halle, DE", lat=51.4825,
             lon=11.9701, category="arson", targeted="A mosque", outcome="Police are investigating.",
             unknowns=["Who did it"], serious=False, private_place=False,
             sources=[dict(url="https://news.example/halle?utm_source=x", publisher="News Example",
                           title="Fire at Halle mosque", published_on="2026-12-02", supports="Date, place and damage")])
    d.update(kw)
    return d


def candidate(title="Fire at a mosque in Halle", date="2026-12-01", place="Halle", **kw):
    r = client.post("/api/agent/candidates", headers=agent(),
                    json={"chunk": "sample", "items": [{"title": title, "date": date, "place": place, **kw}]})
    assert r.status_code == 201, r.text
    return r.json()["items"][0]


def research(iid, who="hermes-0", **kw):
    f = dict(url="https://register.example/7", publisher="Register", title="Fire at Halle mosque", says="Door burned",
             same_incident=True)
    return client.post("/api/agent/research", headers=agent(who), json={"incident_id": iid, "research": {
        "searches": ["Halle Moschee Brand", "Halle mosque fire", "incendie mosquée Halle"], "findings": [f], **kw}})


def submit(iid, d=None, who="hermes-1", researched=True):
    if researched:
        assert research(iid).status_code == 201
    return client.post("/api/agent/drafts", headers=agent(who), json={"incident_id": iid, "draft": d or draft()})


def check(iid, did, verdict="supported", who="hermes-2", names_ok=True):
    return client.post("/api/agent/checks", headers=agent(who), json={
        "incident_id": iid, "draft_id": did, "verdict": verdict, "notes": "Opened the page, facts match.",
        "opened": ["https://news.example/halle"], "names_ok": names_ok})


def gate(iid, **body):
    return client.post(f"/api/gate/incidents/{iid}", headers=GATE, json=body)


def volunteer():
    uid = db.create_user("m@example.org", "pass-word-12345", "VERIFIER") or db.get_user_by_email("m@example.org")["id"]
    c = TestClient(app_module.app)
    c.cookies.set("dxmap_session", db.create_session(uid))
    return c


def decide(iid, did, action="approve", note="", by=None, names_ok=True):
    return (by or volunteer()).post(f"/api/admin/incidents/{iid}/review",
                                    json={"draft_id": did, "action": action, "note": note, "names_ok": names_ok})


def ready(d=None, **kw):
    """A draft that passed the quality gate and waits for the volunteers."""
    iid = candidate(**kw)["incident_id"]
    did = submit(iid, d).json()["draft_id"]
    check(iid, did)
    r = gate(iid, action="pass", draft_id=did)
    assert r.status_code == 200, r.text
    return iid, did


def published(d=None, **kw):
    iid, did = ready(d, **kw)
    r = decide(iid, did)
    assert r.status_code == 200, r.text
    return iid


# ---- one entry per incident ------------------------------------------------ #

def test_the_same_page_is_stored_once_whatever_its_tracking_tag():
    assert lead("A", url="https://www.news.example/a?utm_source=x")
    assert lead("B", url="http://news.example/a/") is None
    with db._conn() as c, pytest.raises(Exception):
        c.execute("INSERT INTO reports (source, title, created_at, url_key) VALUES ('x', 't', 1, 'news.example/a')")


def test_posts_about_one_attack_in_several_languages_become_one_incident_with_every_link():
    ids = [lead("Arson attack on mosque in Halle"), lead("Brandanschlag auf Moschee in Halle", ts=NOW + DAY),
           lead("Incendie criminel contre une mosquée à Halle", ts=NOW + 2 * DAY)]
    incidents.assign_new()
    assert len({group_of(i) for i in ids}) == 1
    body = listed()
    assert body["total"] == 1 and body["incidents"][0]["n_leads"] == 3
    file = client.get(f"/api/incidents/{group_of(ids[0])}").json()
    assert len({x["url"] for x in file["leads"]}) == 3


@pytest.mark.parametrize("title,place,later", [
    ("Shooting at mosque in Halle", "Halle, DE", 0),             # another kind of attack
    ("Arson attack on mosque in Leipzig", "Leipzig, DE", 0),     # another town
    ("Arson attack on synagogue in Halle", "Halle, DE", 0),      # another target
    ("Second fire at a mosque in Halle", "Halle, DE", 20 * DAY),  # weeks later
])
def test_different_events_stay_apart(title, place, later):
    a = lead("Arson attack on mosque in Halle", ts=NOW - 30 * DAY)
    b = lead(title, place=place, ts=NOW - 30 * DAY + later)
    incidents.assign_new()
    assert group_of(a) != group_of(b)


def test_one_headline_in_two_towns_is_two_incidents():
    a = lead("Mosque attacked by unknown people at night", place="Halle, DE")
    b = lead("Mosque attacked by unknown people at night", place="Leipzig, DE")
    incidents.assign_new()
    assert group_of(a) != group_of(b)


def test_a_country_is_too_wide_to_group_by_target():
    a = lead("Arson attack on a mosque", place="Germany")
    b = lead("Moschee: Brandanschlag gemeldet", place="Germany")
    incidents.assign_new()
    assert group_of(a) != group_of(b)


def test_a_persons_own_report_is_never_folded_into_a_group():
    a = lead("Arson attack on mosque in Halle")
    b = db.insert_report(source="user", external_id="u1", title="Arson attack on mosque in Halle", body="b",
                         category="arson", lat=51.0, lon=11.0, place="user-reported")
    incidents.assign_new()
    assert group_of(a) != group_of(b)
    assert listed()["total"] == 1     # and it stays private until a person reviewed it


def test_grouping_works_across_runs():
    a = lead("Arson attack on mosque in Halle")
    incidents.assign_new()
    b = lead("Brandanschlag auf Moschee in Halle", ts=NOW + DAY)
    assert incidents.assign_new() == 1 and incidents.assign_new() == 0
    assert group_of(a) == group_of(b)


def test_backfill_in_batches_groups_like_one_run():
    for i in range(3):
        lead("Arson attack on mosque in Halle", ts=NOW + i * DAY)
        lead(f"Entirely separate matter {i}", place=f"Place{i}, DE")
    assert incidents.backfill(batch=2) == 6
    assert sorted(x["n_leads"] for x in incidents.snapshot(False)) == [1, 1, 1, 3]


def test_taking_down_every_lead_takes_the_incident_down_at_once():
    a = lead("Arson attack on mosque in Halle")
    incidents.assign_new()
    assert listed()["total"] == 1
    db.set_status(a, "dismissed")
    assert listed()["total"] == 0
    db.set_status(a, "unverified")
    assert listed()["total"] == 1
    db.delete_report(a)
    assert listed()["total"] == 0


def test_only_changes_to_the_public_list_make_it_rebuild():
    a = lead("Arson attack on mosque in Halle")
    incidents.assign_new()
    n = incidents.revision()
    lead("Something newly collected in Leipzig", place="Leipzig, DE")
    assert incidents.revision() == n                # not grouped yet, so in no list
    db.set_status(a, "dismissed")
    assert incidents.revision() > n


# ---- chunks and agents ----------------------------------------------------- #

def test_the_same_chunk_twice_adds_nothing_and_stays_private():
    first, again = candidate(), candidate()
    assert first["result"] == "queued" and again["result"] == "already_given"
    assert again["incident_id"] == first["incident_id"]
    assert listed()["total"] == 0
    assert client.get(f"/api/incidents/{first['incident_id']}").status_code == 404


def _row(iid):
    with db._conn() as c:
        return dict(c.execute("SELECT occurred_on, place, review FROM incidents WHERE id = ?", (iid,)).fetchone())


def test_a_corrected_date_updates_the_incident_instead_of_adding_one():
    iid = candidate(date="2026-12-09")["incident_id"]                 # really 12.09.
    did = submit(iid, draft(occurred_on="2026-12-09", sources=[dict(draft()["sources"][0], published_on="2026-12-10")])).json()["draft_id"]
    got = candidate(date="2026-09-12")
    assert (got["result"], got["incident_id"], got["changed"]) == ("updated", iid, ["occurred_on"])
    assert _row(iid)["occurred_on"] == "2026-09-12"
    assert check(iid, did).status_code == 201 and gate(iid, action="pass", draft_id=did).status_code == 409   # draft on the old date
    t = client.post("/api/agent/tasks?role=investigator", headers=agent()).json()["tasks"][0]
    assert t["given"]["date"] == "2026-09-12" and "2026-12-09 -> 2026-09-12" in t["returned_because"]
    assert candidate(date="2026-12-09")["result"] == "already_given"  # the old chunk again does not undo it
    assert _row(iid)["occurred_on"] == "2026-09-12"


def test_the_same_registry_page_is_the_same_incident_but_a_list_page_is_not():
    page = ["https://www.berliner-register.de/vorfall/0c1f-22/"]
    a = candidate(title="Slurs at a station", links=page)
    b = candidate(title="Transphobic insult, Lichtenberg", place="Berlin", links=page)
    assert b["result"] == "updated" and b["incident_id"] == a["incident_id"]
    both = ["https://www.berliner-register.de/chronik"]
    c, d = candidate(title="Poster torn down", links=both), candidate(title="Man insulted in a shop", links=both)
    assert c["incident_id"] != d["incident_id"]


def test_the_same_title_and_place_on_another_day_is_another_incident():
    a, b = candidate(date="2026-10-20"), candidate(date="2026-11-23")
    assert b["result"] == "queued" and a["incident_id"] != b["incident_id"]


def test_correcting_a_live_incident_only_queues_a_follow_up():
    iid = published()
    assert candidate(date="2026-01-12", corrects=iid)["result"] == "updated"
    assert client.get(f"/api/incidents/{iid}").json()["date"] == "2026-12-01"
    t = client.post("/api/agent/tasks?role=followup", headers=agent()).json()["tasks"]
    assert t[0]["incident_id"] == iid and "2026-01-12" in t[0]["returned_because"]


def test_a_date_after_the_article_is_refused_as_a_mix_up():
    late = draft(occurred_on="2026-12-09", sources=[dict(draft()["sources"][0], published_on="2026-09-14")])
    r = submit(candidate()["incident_id"], late)
    assert r.status_code == 422 and "2026-09-12" in r.json()["detail"]


def test_a_candidate_names_the_incident_it_may_duplicate():
    a = lead("Arson attack on mosque in Halle, door burned", ts=incidents._ts_of("2026-12-02"))
    incidents.assign_new()
    got = candidate(title="Arson attack on a mosque, door burned")
    assert [m["incident_id"] for m in got["possible_matches"]] == [group_of(a)]


def test_parallel_agents_never_get_the_same_task():
    for i in range(4):
        candidate(title=f"Separate event number {i} somewhere", place=f"Town{i}")
    take = lambda who: {t["incident_id"] for t in client.post(  # noqa: E731
        "/api/agent/tasks?n=2", headers=agent(who)).json()["tasks"]}
    a, b, c = take("one"), take("two"), take("three")
    assert len(a) == len(b) == 2 and not a & b and not c


def test_deep_research_comes_before_the_write_up_and_its_links_are_published():
    iid = candidate()["incident_id"]
    tasks = lambda role, who: client.post(f"/api/agent/tasks?role={role}", headers=agent(who)).json()["tasks"]  # noqa: E731
    assert tasks("investigator", "w1") == []                       # nothing researched yet
    assert submit(iid, researched=False).status_code == 409
    assert tasks("researcher", "r1")[0]["incident_id"] == iid
    other = dict(url="https://news.example/other-case", publisher="News", title="Another case", says="A similar fire",
                 same_incident=False)
    same = dict(other, url="https://paper.example/halle", title="Halle: fire at mosque", same_incident=True)
    assert research(iid, "r1", searches=["only one"]).status_code == 422
    assert research(iid, "r1", findings=[same, other]).status_code == 201
    assert tasks("researcher", "r1") == []                         # not searched twice
    t = tasks("investigator", "w1")[0]
    assert t["research"]["findings"][0]["url"] == same["url"]
    did = submit(iid, researched=False).json()["draft_id"]
    check(iid, did)
    gate(iid, action="pass", draft_id=did)
    decide(iid, did)
    x = client.get(f"/api/incidents/{iid}").json()
    assert [m["url"] for m in x["mentions"]] == [same["url"]]     # the unrelated page is not listed
    assert len(x["sources"]) == 1 and x["n_sources"] == 2


def test_agent_cannot_reach_the_gate_or_mark_human_verified():
    iid = candidate()["incident_id"]
    did = submit(iid).json()["draft_id"]
    r = client.post(f"/api/gate/incidents/{iid}", headers=agent(), json={"action": "pass", "draft_id": did})
    assert r.status_code == 401
    r = client.post("/api/service/review/1", headers=agent(), json={"status": "verified", "moderator": "vol_" + "a" * 32})
    assert r.status_code in (401, 503)
    assert listed()["total"] == 0


def test_keys_are_off_until_set_and_must_differ(monkeypatch):
    monkeypatch.setattr(incident_routes, "AGENT_TOKEN", "")
    assert client.post("/api/agent/tasks", headers=agent()).status_code == 503
    monkeypatch.setattr(incident_routes, "AGENT_TOKEN", "gate-key")
    assert client.get("/api/gate/drafts", headers=GATE).status_code == 503


# ---- the gate -------------------------------------------------------------- #

def test_approval_publishes_the_report_but_never_as_human_verified():
    iid = published()
    x = client.get(f"/api/incidents/{iid}").json()
    assert x["review"] == "sources" and x["has_report"]
    assert x["nvs_report"]["outcome"] == "Police are investigating."
    assert x["sources"][0]["publisher"] == "News Example"
    assert (x["date"], x["date_basis"]) == ("2026-12-01", "checked")
    assert listed(review="human")["total"] == 0 and listed(review="sources")["total"] == 1


def test_approval_needs_a_separate_supporting_check():
    iid = candidate()["incident_id"]
    did = submit(iid).json()["draft_id"]
    assert gate(iid, action="pass", draft_id=did).status_code == 409
    assert check(iid, did, who="hermes-1").status_code == 409       # its own author
    check(iid, did, verdict="not_supported")
    assert gate(iid, action="pass", draft_id=did).status_code == 409


def test_serious_incidents_need_two_publishers():
    iid = candidate()["incident_id"]
    same = [dict(url=f"https://news.example/{i}", publisher="N1", title="Title", supports="All of it") for i in range(2)]
    did = submit(iid, draft(serious=True, sources=same)).json()["draft_id"]
    check(iid, did)
    assert gate(iid, action="pass", draft_id=did).status_code == 409


@pytest.mark.parametrize("bad", [
    {"occurred_on": "late October"}, {"occurred_on": "2099-01-01"}, {"sources": []}, {"category": "far_right_mention"},
    {"category": "nonsense"},
    {"sources": [dict(url="javascript:alert(1)", publisher="NN", title="Title", supports="everything")]},
])
def test_drafts_that_break_the_rules_are_refused(bad):
    assert submit(candidate()["incident_id"], draft(**bad)).status_code == 422


def test_a_returned_draft_goes_back_to_the_queue_with_the_reason():
    iid = candidate()["incident_id"]
    did = submit(iid).json()["draft_id"]
    assert client.post("/api/agent/tasks?role=investigator", headers=agent()).json()["tasks"] == []
    assert gate(iid, action="return", draft_id=did, note="The date is not in the source").status_code == 200
    t = client.post("/api/agent/tasks?role=investigator", headers=agent()).json()["tasks"][0]
    assert t["incident_id"] == iid and t["returned_because"] == "The date is not in the source"


def test_only_a_volunteer_puts_an_incident_live():
    iid, did = ready()
    assert listed()["total"] == 0 and client.get(f"/api/incidents/{iid}").status_code == 404
    assert gate(iid, action="approve", draft_id=did).status_code == 422
    for headers in ({}, agent(), GATE):
        assert client.get("/api/admin/incidents/review", headers=headers).status_code == 401
        r = client.post(f"/api/admin/incidents/{iid}/review", headers=headers, json={"draft_id": did, "action": "approve"})
        assert r.status_code == 401
    waiting = volunteer().get("/api/admin/incidents/review").json()["drafts"]
    assert [d["id"] for d in waiting] == [did] and waiting[0]["checks"][0]["verdict"] == "supported"
    assert decide(iid, did).status_code == 200
    assert listed()["total"] == 1
    assert decide(iid, did).status_code == 409      # already decided
    assert volunteer().get("/api/admin/incidents/review").json()["drafts"] == []


def test_a_draft_must_pass_the_gate_before_volunteers_can_approve_it():
    iid = candidate()["incident_id"]
    did = submit(iid).json()["draft_id"]
    assert decide(iid, did).status_code == 409


def test_a_refused_draft_never_goes_live_and_is_not_investigated_again():
    iid, did = ready()
    assert decide(iid, did, "refuse", "Not a hate crime").status_code == 200
    assert listed()["total"] == 0
    assert client.post("/api/agent/tasks?role=investigator", headers=agent()).json()["tasks"] == []
    gate(iid, action="restore")
    assert len(client.post("/api/agent/tasks?role=investigator", headers=agent()).json()["tasks"]) == 1


def test_a_comment_goes_to_the_agents_and_comes_back_beside_the_next_draft():
    iid, did = ready()
    assert decide(iid, did, "comment", " ").status_code == 422
    assert decide(iid, did, "comment", "Which mosque was it?").status_code == 200
    t = client.post("/api/agent/tasks?role=investigator", headers=agent()).json()["tasks"][0]
    assert t["returned_because"] == "Which mosque was it?"
    new = submit(iid).json()["draft_id"]
    check(iid, new)
    gate(iid, action="pass", draft_id=new)
    d = volunteer().get("/api/admin/incidents/review").json()["drafts"][0]
    assert d["id"] == new and [c["text"] for c in d["comments"]] == ["Which mosque was it?"]


def test_a_follow_up_changes_the_live_report_only_after_a_volunteer_approves():
    iid = published()
    ask = lambda: client.post("/api/agent/tasks?role=followup", headers=agent()).json()["tasks"]  # noqa: E731
    assert ask() == []                               # checked a moment ago
    with db._conn() as c:
        c.execute("UPDATE incidents SET checked_at = checked_at - ?", (30 * DAY,))
    t = ask()[0]
    assert t["incident_id"] == iid and t["published"]["sources"]
    did = submit(iid, draft(outcome="A court convicted two people.")).json()["draft_id"]
    check(iid, did)
    gate(iid, action="pass", draft_id=did)
    assert client.get(f"/api/incidents/{iid}").json()["nvs_report"]["outcome"] == "Police are investigating."
    decide(iid, did)
    assert client.get(f"/api/incidents/{iid}").json()["nvs_report"]["outcome"] == "A court convicted two people."


def test_merge_keeps_every_link_and_can_be_undone():
    a = lead("Arson attack on mosque in Halle")
    incidents.assign_new()
    iid = published()
    assert listed()["total"] == 2
    assert gate(group_of(a), action="merge", into=iid).status_code == 200
    assert listed()["total"] == 1
    merged = client.get(f"/api/incidents/{group_of(a)}").json()      # the old address still works
    assert merged["id"] == iid and len(merged["leads"]) == 1 and len(merged["sources"]) == 1 and len(merged["mentions"]) == 1
    assert gate(iid, action="merge", into=group_of(a)).status_code == 404    # no loop
    assert gate(group_of(a), action="restore").status_code == 200
    assert listed()["total"] == 2


# ---- locations ------------------------------------------------------------- #

def test_investigated_places_are_exact_except_homes_and_shelters():
    x = client.get(f"/api/incidents/{published()}").json()
    assert (x["lat"], x["lon"], x["fuzzed"]) == (51.4825, 11.9701, False)
    iid = published(draft(private_place=True), title="Fire at asylum housing")
    y = client.get(f"/api/incidents/{iid}").json()
    assert y["fuzzed"] is True and (y["lat"], y["lon"]) != (51.4825, 11.9701)
    assert "private_place" not in y


def test_a_reporters_choice_decides_and_matches_the_report_feed():
    for exact in (True, False):
        rid = db.insert_report(source="user", external_id=f"u{exact}", title="Filed by a person", body="b", category="violence",
                               lat=52.5, lon=13.4, place="user-reported", show_exact=exact)
        db.set_status(rid, "verified", edited_by="a@example.org", by_human=True)
        incidents.assign_new()
        pin = next(x for x in client.get("/api/incidents/map").json()["incidents"] if x["report_id"] == rid)
        feed = next(x for x in client.get("/api/reports").json()["reports"] if x["id"] == rid)
        assert ((pin["lat"], pin["lon"]) == (52.5, 13.4)) is exact
        # Two different blurs of one point could be averaged: they must agree.
        assert (pin["lat"], pin["lon"]) == (feed["lat"], feed["lon"])


# ---- public pages ---------------------------------------------------------- #

def test_the_map_is_capped_but_the_list_and_counts_are_not(monkeypatch):
    monkeypatch.setattr(incident_routes, "MAP_LIMIT", 5)
    for i in range(12):
        lead(f"Entirely separate matter {i}", place=f"Place{i}, DE", ts=NOW - i * DAY)
    incidents.assign_new()
    m = client.get("/api/incidents/map").json()
    assert len(m["incidents"]) == 5 and m["total"] == 12
    seen = [x["id"] for p in (1, 2, 3) for x in listed(per_page=5, page=p)["incidents"]]
    assert len(seen) == len(set(seen)) == 12
    assert client.get("/api/incidents/stats").json()["total"] == 12


def test_the_map_answers_304_until_something_changes():
    a = lead("Arson attack on mosque in Halle")
    incidents.assign_new()
    tag = client.get("/api/incidents/map").headers["etag"]
    assert client.get("/api/incidents/map", headers={"If-None-Match": tag}).status_code == 304
    db.set_status(a, "dismissed")
    assert client.get("/api/incidents/map", headers={"If-None-Match": tag}).status_code == 200


def test_filters_and_charts_agree():
    lead("Arson attack on mosque in Halle", category="arson", ts=incidents._ts_of("2026-11-10"))
    lead("Assault on a tram in Leipzig", place="Leipzig, DE", ts=incidents._ts_of("2026-12-10"))
    lead("Assault on a man in Lyon", place="Lyon, FR", ts=incidents._ts_of("2026-12-11"))
    lead("Talk about the far right", place="Lyon, FR", category="far_right_mention", ts=incidents._ts_of("2026-12-12"))
    incidents.assign_new()
    for f, n in [({}, 3), ({"context": True}, 4), ({"country": "DE"}, 2), ({"category": "arson"}, 1),
                 ({"date_from": "2026-12-01"}, 2), ({"date_to": "2026-11"}, 1), ({"q": "lyon"}, 1), ({"review": "human"}, 0)]:
        s = client.get("/api/incidents/stats", params=f).json()
        assert s["total"] == n == client.get("/api/incidents", params=f).json()["total"], f
        assert sum(s["by_day"].values()) == sum(s["by_category"].values()) == n


def test_public_text_carries_no_handles_and_csv_no_formulas():
    lead("=HYPERLINK(1) attack on @someone@social.example in Halle")
    incidents.assign_new()
    r = client.get("/api/incidents/export.csv")
    assert r.headers["cache-control"] == "private, no-store"
    row = list(csv.reader(io.StringIO(r.text.lstrip("\ufeff"))))[1]
    assert row[3].startswith("'=") and "someone" not in r.text
    iid = listed()["incidents"][0]["id"]
    assert "someone" not in client.get(f"/api/incidents/{iid}").json()["title"]


def test_a_moderator_can_hide_and_restore_a_whole_group():
    a = lead("Arson attack on mosque in Halle")
    lead("Brandanschlag auf Moschee in Halle")
    incidents.assign_new()
    iid = group_of(a)
    assert client.post(f"/api/admin/incidents/{iid}/reject").status_code == 401
    mod = volunteer()
    assert mod.post(f"/api/admin/incidents/{iid}/reject").status_code == 200
    assert incidents.snapshot(False) == []
    assert mod.post(f"/api/admin/incidents/{iid}/restore").status_code == 200
    assert len(incidents.snapshot(False)) == 1


def test_an_incident_page_and_a_takedown_notice():
    iid = published()
    assert client.get(f"/incidents/{iid}").status_code == 200
    body = {"incident_id": iid, "reason": "This is about another town", "good_faith": True}
    assert client.post("/api/report-entry", json=body).status_code == 201
    assert client.post("/api/report-entry", json={**body, "incident_id": 99999}).status_code == 404


# ---- reports from people --------------------------------------------------- #

def _file(evidence="", **kw):
    return client.post("/api/reports", json={"title": "Shouted at in the tram", "reason": "Two people were insulted",
                                             "category": "harassment", "lat": 52.5, "lon": 13.4, "evidence": evidence, **kw})


def test_a_persons_report_without_a_link_alerts_the_admins_at_once(monkeypatch):
    sent = []
    monkeypatch.setattr(app_module.mailer, "send", lambda to, subject, text: sent.append((to, subject, text)) or True)
    db.create_user("boss@example.org", "pass-word-12345", "ADMIN")
    db.create_user("helper@example.org", "pass-word-12345", "VERIFIER")
    r = _file()
    assert r.status_code == 201, r.text
    assert [s[0] for s in sent] == ["boss@example.org"]
    text = sent[0][1] + sent[0][2]
    assert f"#{r.json()['id']}" in text and "/admin?status=pending" in text
    # What the person wrote, where, and their edit key never travel by mail.
    assert "insulted" not in text and "tram" not in text and "52.5" not in text and r.json()["edit_token"] not in text
    incidents.assign_new()
    assert listed()["total"] == 0                  # private until the admin acts
    # Published as an unchecked lead it is never called human verified.
    assert rewrite(r.json()["id"], status="unverified").status_code == 200
    assert [x["review"] for x in listed()["incidents"]] == ["lead"]


def rewrite(rid, by=None, **kw):
    return (by or volunteer()).post(f"/api/admin/reports/{rid}/rewrite", json={
        "title": "Insult in a tram", "reason": "Two people were insulted in a tram", "status": "verified",
        "no_personal_data": True, **kw})


def _personal():
    """A report with a name in every field, edited once by the person."""
    r = _file("Witness Erika Musterfrau", title="Erika Musterfrau insulted me", reason="Erika Musterfrau shouted at us",
              impact="Erika Musterfrau scared us").json()
    assert client.patch(f"/api/reports/{r['id']}", json={
        "edit_token": r["edit_token"], "reason": "It was Erika Musterfrau who shouted"}).status_code == 200
    incidents.assign_new()
    return r


def _whole_db():
    with db._conn() as c:
        return "\n".join(c.iterdump())


def test_a_persons_words_are_never_published_as_written(monkeypatch):
    monkeypatch.setattr(app_module, "SERVICE_TOKEN", "svc")
    rid = _personal()["id"]
    boss = volunteer()
    for status in ("verified", "unverified"):
        assert boss.patch(f"/api/admin/reports/{rid}", json={"status": status}).status_code == 409
        assert client.post(f"/api/service/review/{rid}", headers={"X-Service-Token": "svc"},
                           json={"status": status, "moderator": "vol_" + "a" * 32}).status_code == 409
    assert listed()["total"] == 0
    assert boss.patch(f"/api/admin/reports/{rid}", json={"status": "dismissed"}).status_code == 200


def test_rewriting_leaves_no_trace_of_the_original():
    r = _personal()
    assert "Musterfrau" in _whole_db()
    assert rewrite(r["id"]).status_code == 200
    assert "Musterfrau" not in _whole_db()                    # row, history and incident log
    x = client.get(f"/api/incidents/{listed()['incidents'][0]['id']}").json()
    assert (x["title"], x["review"]) == ("Insult in a tram", "human")
    assert "raw" not in x
    # The person's own edit link cannot put the name back.
    assert client.patch(f"/api/reports/{r['id']}", json={
        "edit_token": r["edit_token"], "reason": "Erika Musterfrau"}).status_code == 409


def test_a_later_correction_is_not_kept_in_the_history_either():
    rid = _personal()["id"]
    rewrite(rid, reason="A woman called Musterfrau shouted", status="unverified")
    assert volunteer().patch(f"/api/admin/reports/{rid}/fields", json={"reason": "A woman shouted"}).status_code == 200
    assert "Musterfrau" not in "".join(str(h) for h in db.get_report_history(rid))


@pytest.mark.parametrize("text,ok", [
    ("Call me at erika@example.org", False), ("Call 0171 23456789 for more", False), ("Call +49 171 2345678", False),
    ("Posted by @erika_m on her page", False), ("On 12.09.2026 at 18:30, line 20357 Hamburg", True),
    ("See https://social.example/@press/11 for the photo", True), ("Between 2026-12-09 and 2026-12-10", True)])
def test_personal_data_a_pattern_can_find_is_refused(text, ok):
    assert (rewrite(_personal()["id"], reason=text).status_code == 200) is ok


def test_the_reviewer_must_state_that_nothing_personal_is_left():
    assert rewrite(_personal()["id"], no_personal_data=False).status_code == 422
    assert client.post("/api/admin/reports/1/rewrite", json={}).status_code == 401
    rid = lead("Arson attack on mosque in Halle")
    assert rewrite(rid).status_code == 404                    # only reports from people


def test_agents_never_see_a_persons_own_words():
    rid = _personal()["id"]
    def seen():
        got = client.post("/api/agent/tasks?role=researcher&n=10", headers=agent()).json()
        with db._conn() as c:
            c.execute("UPDATE incidents SET claimed_until = 0")
        return str(got) + str(candidate(title=f"Erika Musterfrau insulted people {time.time()}",
                                        date=None, place=None)["possible_matches"])
    with db._conn() as c:       # published before this rule existed
        c.execute("UPDATE reports SET status = 'unverified' WHERE id = ?", (rid,))
    assert "insulted me" not in seen() and "who shouted" not in seen()
    rewrite(rid, status="unverified")
    assert "Two people were insulted in a tram" in seen()


def test_no_alert_when_a_link_is_given_and_a_flood_is_capped(monkeypatch):
    sent = []
    monkeypatch.setattr(app_module.mailer, "send", lambda *a: sent.append(a) or True)
    monkeypatch.setenv("DXMAP_NOTIFY_EMAIL", "a@example.org")
    assert _file("see https://news.example/story").status_code == 201
    assert sent == []
    for i in range(app_module.ALERTS_PER_HOUR + 5):
        app_module.alert_admins(i, "violence")
    assert len(sent) == app_module.ALERTS_PER_HOUR


def test_a_private_name_stops_a_draft_at_the_gate():
    iid = candidate()["incident_id"]
    did = submit(iid, draft()).json()["draft_id"]
    task = client.post("/api/agent/tasks?role=checker", headers=agent("hermes-2")).json()["tasks"][0]
    assert task["research"]["findings"][0]["title"]           # the checker sees every title that would be public
    assert check(iid, did, names_ok=False).status_code == 201
    r = gate(iid, action="pass", draft_id=did)
    assert r.status_code == 409 and "name" in r.json()["detail"]
    assert client.post("/api/agent/checks", headers=agent("hermes-2"), json={
        "incident_id": iid, "draft_id": did, "verdict": "supported", "notes": "Opened the page.",
        "opened": ["https://news.example/halle"]}).status_code == 422      # the checker must answer


def test_research_after_the_check_is_not_published_with_it():
    iid = candidate()["incident_id"]
    did = submit(iid, draft()).json()["draft_id"]
    assert check(iid, did).status_code == 201 and gate(iid, action="pass", draft_id=did).status_code == 200
    assert research(iid, "hermes-9", title="Unchecked headline", url="https://late.example/1").status_code == 201
    assert decide(iid, did).status_code == 200
    page = client.get(f"/api/incidents/{iid}").text
    assert "Unchecked headline" not in page and "Fire at Halle mosque" in page


def test_a_volunteer_confirms_the_names_before_anything_goes_live():
    iid = candidate()["incident_id"]
    did = submit(iid, draft()).json()["draft_id"]
    assert check(iid, did).status_code == 201 and gate(iid, action="pass", draft_id=did).status_code == 200
    assert decide(iid, did, names_ok=False).status_code == 422
    assert client.get(f"/api/incidents/{iid}").status_code == 404
    assert decide(iid, did).status_code == 200


def test_reports_of_a_hidden_incident_leave_the_public_feed():
    keep = lead("Moschee in Halle beschmiert, Polizei ermittelt")
    named = lead("Synagoge in Kiel angegriffen", place="Kiel, DE", lat=54.32, lon=10.13)
    merged = lead("Angriff auf Bahnhof in Bonn", place="Bonn, DE", lat=50.73, lon=7.1)
    incidents.assign_new()
    gate = {"X-Gate-Token": "gate-key"}

    def act(rid, **body):
        r = client.post(f"/api/gate/incidents/{group_of(rid)}", headers=gate, json=body)
        assert r.status_code == 200, r.text

    def feed():
        return {r["id"] for r in client.get("/api/reports").json()["reports"]}

    assert feed() == {keep, named, merged}
    act(merged, action="merge", into=group_of(named))
    assert feed() == {keep, named, merged}
    act(named, action="reject", note="names a private person")
    assert feed() == {keep}
    # A reviewer still needs it, to rewrite or dismiss the report itself.
    assert {named, merged} <= {r["id"] for r in db.list_reports(viewer_is_reviewer=True)}
    act(named, action="restore")
    assert feed() == {keep, named, merged}


# ---- the pin of a draft ----------------------------------------------------- #

@pytest.mark.parametrize("place, lat, lon", [
    ("City centre, Bayreuth, Bavaria, DE", 49.95, 11.58),
    ("Municipal cemetery, Goch, North Rhine-Westphalia, DE", 51.68, 6.16),
    ("Synagogue of the Jewish community of the Rhine-Palatinate, Speyer, Rhineland-Palatinate, DE", 49.32, 8.43),
    ("Brandenburg Gate, Berlin-Mitte, DE", 52.52, 13.40),
    ("Station, Frankfurt (Oder), Brandenburg, DE", 52.35, 14.55),
    ("North Rhine-Westphalia, DE", 51.43, 7.66),           # only the state is known: its centre is honest
])
def test_a_draft_without_coordinates_is_pinned_in_its_town(place, lat, lon, monkeypatch):
    monkeypatch.setattr(incident_routes.geolocate, "nominatim_search", lambda *a, **k: [])
    iid = candidate()["incident_id"]
    assert submit(iid, draft(place=place, lat=None, lon=None)).status_code == 201
    p = client.get("/api/gate/drafts", headers=GATE).json()["drafts"][0]["payload"]
    assert (p["lat"], p["lon"]) == (pytest.approx(lat, abs=0.05), pytest.approx(lon, abs=0.05)) and p["town_only"]


def test_a_town_that_is_not_found_is_not_pinned_in_the_middle_of_the_state():
    iid = candidate()["incident_id"]
    r = submit(iid, draft(place="Hochsauerlandkreis, North Rhine-Westphalia, DE", lat=None, lon=None))
    assert r.status_code == 422 and "Town, State" in r.json()["detail"]
    r = submit(iid, draft(place="Hochsauerlandkreis, North Rhine-Westphalia, DE", lat=51.35, lon=8.28), researched=False)
    assert r.status_code == 201


def test_a_place_in_another_country_is_not_taken():
    assert incident_routes.geolocate.from_place("Main Street, Paris, Texas, US") is None


def test_the_gate_can_call_back_a_draft_no_volunteer_has_decided_on():
    iid, did = ready()
    assert gate(iid, action="return", draft_id=did, note="The pin is in the wrong town").status_code == 200
    assert volunteer().get("/api/admin/incidents/review").json()["drafts"] == []
    assert decide(iid, did).status_code == 409
    t = client.post("/api/agent/tasks?role=investigator", headers=agent()).json()["tasks"][0]
    assert t["returned_because"] == "The pin is in the wrong town"
    live, done = ready(title="Swastika on a school in Kassel", date="2026-11-03", place="Kassel")
    assert decide(live, done).status_code == 200
    assert gate(live, action="return", draft_id=done, note="too late").status_code == 409


def nominatim(monkeypatch, *hits):
    asked = []
    monkeypatch.setattr(incident_routes.geolocate, "nominatim_search",
                        lambda q, *a, **k: asked.append(q) or [dict(lat=str(a), lon=str(b)) for a, b in hits])
    return asked


def test_a_named_street_is_pinned_in_place(monkeypatch):
    asked = nominatim(monkeypatch, (52.5069, 13.3322))
    p = incident_routes.pin("Jebensstraße, Berlin-Charlottenburg, DE", "racism", False)
    assert p == {"lat": 52.5069, "lon": 13.3322, "town_only": False}
    assert asked == ["Jebensstraße, Berlin-Charlottenburg, DE"]
    incident_routes.pin("Kreutzigerstraße and Boxhagener Straße, Berlin-Friedrichshain, DE", "racism", False)
    assert asked[-2:] == ["Kreutzigerstraße, Berlin-Friedrichshain, DE", "Boxhagener Straße, Berlin-Friedrichshain, DE"]


def test_a_street_of_the_same_name_in_another_town_is_not_taken(monkeypatch):
    nominatim(monkeypatch, (48.1, 11.5))
    p = incident_routes.pin("Jebensstraße, Berlin-Charlottenburg, DE", "racism", False)
    assert p["town_only"] and p["lat"] == pytest.approx(52.52)


@pytest.mark.parametrize("place, category, private", [
    ("Grevener Straße, Münster, North Rhine-Westphalia, DE", "other", True),
    ("Hauptstraße, Bayreuth, Bavaria, DE", "sexual_violence", False),
])
def test_private_sensitive_and_vague_places_are_never_looked_up_outside(monkeypatch, place, category, private):
    asked = nominatim(monkeypatch, (51.96, 7.62))
    assert incident_routes.pin(place, category, private)["town_only"] and asked == []


def test_waiting_drafts_can_be_pinned_again(monkeypatch):
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
    import repin_drafts
    nominatim(monkeypatch)
    iid, did = ready(draft(place="Jebensstraße, Berlin-Charlottenburg, DE", lat=None, lon=None))
    given = ready(title="Swastika on a school in Kassel", date="2026-11-03", place="Kassel")[1]
    nominatim(monkeypatch, (52.5069, 13.3322))

    def pins():
        return {d["id"]: (d["payload"]["lat"], d["payload"]["lon"]) for d in incidents.drafts("ready")}

    before = pins()
    assert repin_drafts.repin(apply=False) == 1 and pins() == before
    assert repin_drafts.repin(apply=True) == 1
    assert pins() == {**before, did: (52.5069, 13.3322)} and before[given] == (51.4825, 11.9701)
    assert repin_drafts.repin(apply=True) == 0


# ---- incidents without a known place ----------------------------------------- #

def test_incidents_without_a_place_are_on_the_research_page_but_not_on_the_map():
    here = lead("Moschee in Halle beschmiert, Polizei ermittelt")
    nowhere = lead("Rassistischer Angriff auf Erika Beispiel", place=None, lat=None, lon=None)
    filed = lead("Someone told us, no place given", place=None, lat=None, lon=None, source="user")
    incidents.assign_new()
    ids = lambda **p: {x["id"] for x in listed(**p)["incidents"]}
    assert ids() == {group_of(here)}, "nobody has judged yet that it is an incident"
    incidents.sort_leads({group_of(nowhere): "real"}, "agent:a")
    assert ids() == {group_of(here), group_of(nowhere)}, "a person's own report still waits for a reviewer"
    assert ids(placed="no") == {group_of(nowhere)} and ids(placed="yes") == {group_of(here)}
    assert client.get("/api/incidents?placed=maybe").status_code == 422
    s = client.get("/api/incidents/stats?context=true").json()
    assert (s["total"], s["unplaced"], s["by_country"][""]) == (2, 1, 1)
    m = client.get("/api/incidents/map?context=true").json()
    assert [p["id"] for p in m["incidents"]] == [group_of(here)] and m["total"] == 1
    assert client.get(f"/api/incidents/{group_of(filed)}").status_code == 404

    # Nobody has read it, so its text and link appear nowhere, search included.
    one = client.get(f"/api/incidents/{group_of(nowhere)}")
    assert one.json()["unread"] and one.json()["leads"] == [] and one.json()["title"] == ""
    csv_text = client.get("/api/incidents/export.csv?context=true").text
    assert f"/incidents/{group_of(nowhere)}" in csv_text
    for text in (one.text, csv_text, client.get("/api/incidents?context=true").text):
        assert "Beispiel" not in text
    assert ids(q="Beispiel") == set()
    assert group_of(nowhere) not in {t["incident_id"] for t in incidents.claim("agent:a", "researcher", 20)}

    # A reviewer's check makes it readable.
    db.set_status(nowhere, "verified", "someone@example.org", by_human=True)
    x = client.get(f"/api/incidents/{group_of(nowhere)}").json()
    assert not x["unread"] and x["title"] and len(x["leads"]) == 1


def test_a_lead_without_a_place_does_not_change_an_incident_that_has_one():
    a = lead("Moschee in Halle beschmiert, Polizei ermittelt")
    incidents.assign_new()
    was = client.get(f"/api/incidents/{group_of(a)}").json()
    b = lead("Halle mosque attack, says Erika Beispiel", place=None, lat=None, lon=None)
    with db._conn() as conn:
        conn.execute("UPDATE reports SET incident_id = ? WHERE id = ?", (group_of(a), b))
    assert client.get(f"/api/incidents/{group_of(a)}").json() == was


def test_the_research_page_lists_real_incidents_only():
    a, b, c = (lead(t, place=None, lat=None, lon=None) for t in
               ("Swastika painted on a school wall", "Politicians are all the same", "Something about yesterday"))
    here, opinion = lead("Moschee in Halle beschmiert"), lead("Why I dislike Bielefeld", place="Bielefeld, DE")
    context = lead("General post", category="far_right_mention", place=None, lat=None, lon=None)
    filed = lead("A neighbour insulted me in Hof", source="user", place="Hof, DE")
    incidents.assign_new()
    assert client.get("/api/agent/sorting").status_code == 401
    given = client.get("/api/agent/sorting", headers=agent()).json()["items"]
    assert {i["incident_id"] for i in given} == {group_of(x) for x in (a, b, c, here, opinion)}
    assert group_of(filed) not in {i["incident_id"] for i in given}, "agents do not judge what a person filed"
    assert any("Swastika" in p["title"] for i in given for p in i["posts"])
    assert client.get("/api/agent/sorting", headers=agent()).json()["items"] == [], "handed out once"

    send = lambda path, head, **v: client.post(path, headers=head, json={
        "items": [{"incident_id": i, "verdict": w} for i, w in v["v"].items()]})
    r = send("/api/agent/sorting", agent(), v={group_of(a): "real", group_of(b): "not", group_of(c): "unsure",
                                              group_of(opinion): "not", 999999: "real"})
    assert r.status_code == 201 and r.json()["stored"] == 4
    ids = lambda: {x["id"] for x in listed(context="true")["incidents"]}
    assert ids() == {group_of(a), group_of(here), group_of(filed)}
    assert "verdict" not in client.get("/api/incidents").text
    s = client.get("/api/incidents/stats?context=true").json()
    assert s["total"] == s["all_total"] == 3
    csv_text = client.get("/api/incidents/export.csv?context=true").text
    assert f"/incidents/{group_of(a)}" in csv_text and f"/incidents/{group_of(opinion)}\r" not in csv_text
    # The map is not touched, and agents do not research what is no incident.
    assert group_of(opinion) in {p["id"] for p in client.get("/api/incidents/map").json()["incidents"]}
    assert group_of(opinion) not in {t["incident_id"] for t in incidents.claim("agent:a", "researcher", 20)}

    # An agent cannot change a judgement, the gate can.
    assert send("/api/agent/sorting", agent(), v={group_of(b): "real"}).json()["stored"] == 0
    assert send("/api/gate/sorting", agent(), v={group_of(b): "real"}).status_code == 401
    assert send("/api/gate/sorting", GATE, v={group_of(b): "real"}).json()["stored"] == 1
    assert group_of(b) in ids()


def test_the_gate_can_find_and_merge_repeats_of_one_event():
    a = lead("Attack on a mosque in Milwaukee", place=None, lat=None, lon=None, ts=NOW - 30 * 86400)
    b = lead("Milwaukee mosque shooting reported", place=None, lat=None, lon=None)
    incidents.assign_new()
    incidents.sort_leads({group_of(a): "real", group_of(b): "real"}, "agent:a")
    assert client.get("/api/gate/leads", headers=agent()).status_code == 401
    items = client.get("/api/gate/leads", headers=GATE).json()["items"]
    assert [i["incident_id"] for i in items] == sorted([group_of(a), group_of(b)])
    assert all("Milwaukee" in i["title"] for i in items)
    first, second = (i["incident_id"] for i in items)
    assert gate(second, action="merge", into=first).status_code == 200
    items = client.get("/api/gate/leads", headers=GATE).json()["items"]
    assert [(i["incident_id"], i["links"]) for i in items] == [(first, 2)]
    assert listed()["total"] == 1


def test_a_merged_entry_neither_moves_the_pin_nor_loses_later_posts():
    a = lead("Moschee in Halle beschmiert, Polizei ermittelt", ts=NOW - 3600)
    b = lead("Vandals deface a place of worship overnight", place="Germany", lat=51.0, lon=9.0, source="rss")
    incidents.assign_new()
    keep, other = group_of(a), group_of(b)
    assert keep != other
    was = client.get(f"/api/incidents/{keep}").json()
    assert gate(other, action="merge", into=keep).status_code == 200
    now = client.get(f"/api/incidents/{keep}").json()
    assert (now["title"], now["place"], now["lat"]) == (was["title"], was["place"], was["lat"])
    assert now["n_leads"] == 2
    c = lead("Vandals deface a place of worship overnight", place="Germany", lat=51.0, lon=9.0)
    incidents.assign_new()
    assert group_of(c) == other, "it joins the merged entry"
    assert client.get(f"/api/incidents/{keep}").json()["n_leads"] == 3 and listed()["total"] == 1


def test_a_written_place_stays_in_its_own_country():
    import geolocate
    at = lambda p: (geolocate.from_place(p) or (0, 0, None))[2]
    assert at("Belleville, Ontario, Canada") == at("Belleville, Ontario, CA") == "Belleville, CA"
    assert at("Toronto, Ontario, Canada") == "Toronto, CA"
    assert at("Manchester, GB") == at("Manchester, UK") == "Manchester, UK"
    assert at("London, England, GB") == "London, UK"
    assert at("Goch, Germany") == at("Goch, DE")
    assert at("Trappes, France") == "Trappes, FR"


def test_the_answer_to_a_draft_says_where_the_pin_landed():
    iid = candidate()["incident_id"]
    r = submit(iid, draft(lat=None, lon=None, place="Belleville, Ontario, Canada"))
    assert r.status_code == 201 and (round(r.json()["lat"]), round(r.json()["lon"])) == (44, -77)


def test_a_us_town_is_pinned_in_its_own_state(monkeypatch):
    import geolocate
    assert geolocate.us_town_and_state("Aurora, IL, US") == ("Aurora", "Illinois")
    assert geolocate.us_town_and_state("Springfield, Missouri") == ("Springfield", "Missouri")
    assert geolocate.us_town_and_state("Tbilisi, Georgia") is None and geolocate.us_town_and_state("Jerusalem, IL") is None
    asked = []
    monkeypatch.setattr(geolocate, "nominatim_search",
                        lambda q, *a, **k: asked.append(q) or [{"lat": "41.76", "lon": "-88.32"}])
    iid = candidate()["incident_id"]
    r = submit(iid, draft(lat=None, lon=None, place="Aurora, Illinois, US"))
    assert r.status_code == 201 and (r.json()["lat"], r.json()["lon"]) == (41.76, -88.32)
    assert asked[0] == "Aurora, Illinois, United States"
    # Nothing found: refused, never pinned on the Aurora in Colorado.
    monkeypatch.setattr(geolocate, "nominatim_search", lambda *a, **k: [])
    r = submit(iid, draft(lat=None, lon=None, place="Aurora, Illinois, US"), researched=False)
    assert r.status_code == 422, r.text


def test_the_gate_can_split_off_a_post_that_was_grouped_wrongly():
    a = lead("Moschee in Halle beschmiert, Polizei ermittelt")
    b = lead("A man's kippah was knocked off in Midtown", place="New York, US")
    incidents.assign_new()
    keep, other = group_of(a), group_of(b)
    assert gate(other, action="merge", into=keep).status_code == 200
    assert gate(keep, action="split", report_id=999999).status_code == 404
    assert gate(keep, action="split").status_code == 422
    r = gate(keep, action="split", report_id=b)
    assert r.status_code == 200, r.text
    new = r.json()["new_id"]
    assert group_of(b) == new and {x["id"] for x in listed()["incidents"]} == {keep, new}
    assert client.get(f"/api/incidents/{keep}").json()["n_leads"] == 1
    assert gate(keep, action="split", report_id=a).status_code == 409


def test_an_agent_pins_a_collected_incident_to_the_spot_its_sources_name(monkeypatch):
    import geolocate
    monkeypatch.setattr(geolocate, "town_of",
                        lambda p: (51.48, 11.97, "Halle") if "Halle" in p else None)
    monkeypatch.setattr(geolocate, "street_in_town",
                        lambda p, t: (51.4900, 11.9600) if "straße" in p else None)
    monkeypatch.setattr(geolocate, "venue_in_town", lambda p, t: None)
    a = lead("Fenster an Moschee in Halle eingeworfen")
    b = lead("Hakenkreuz am Rathaus Halle entdeckt", ts=NOW - 40 * DAY)
    c = lead("Belästigung in Halle gemeldet", ts=NOW - 80 * DAY, category="harassment")
    incidents.assign_new()
    todo = client.get("/api/agent/pins", headers=agent()).json()["items"]
    ids = {x["incident_id"] for x in todo}
    assert ids == {group_of(a), group_of(b)} and todo[0]["posts"][0]["url"]

    def send(rid, **kw):
        r = client.post("/api/agent/pins", headers=agent(), json={"items": [{"incident_id": group_of(rid), **kw}]})
        assert r.status_code == 201, r.text
        return r.json()["results"][0]["result"]

    assert send(a, place="Kleine Ulrichstraße 12, Halle, DE") == "refused"       # no source
    assert send(c, place="Merseburger Straße, Halle, DE", url="https://n.example/c") == "refused"
    assert send(a, place="Kleine Ulrichstraße 12, Halle, DE", url="https://n.example/a") == "exact"
    assert send(b) == "none"
    pins = {x["id"]: x for x in client.get("/api/incidents/map").json()["incidents"]}
    got = pins[group_of(a)]
    assert (got["lat"], got["lon"], got["town_centre"]) == (51.49, 11.96, False)
    assert got["place"] == "Kleine Ulrichstraße, Halle, DE" and not got["fuzzed"]   # no house number
    assert pins[group_of(b)]["town_centre"] is True


def test_pins_take_a_town_alone_the_same_venue_name_and_no_drafted_incident(monkeypatch):
    import geolocate
    monkeypatch.setattr(geolocate, "town_of", lambda p: (51.48, 11.97, "Halle") if "Halle" in p else None)
    monkeypatch.setattr(geolocate, "nominatim_search", lambda q, n: [
        {"class": "amenity", "type": "fuel", "name": "Sol Tankstelle", "lat": "51.481", "lon": "11.971"},
        {"class": "amenity", "type": "school", "name": "Haus der Kulturen", "lat": "51.482", "lon": "11.972"}])
    town = (51.48, 11.97, "Halle")
    assert geolocate.venue_in_town("Bahnhof Sol, Halle, DE", town) is None
    assert geolocate.venue_in_town("Haus der Kulturen, Halle, DE", town) == (51.482, 11.972)
    incidents._pinning.clear()     # leases outlive the per-test database
    a = lead("Angriff in Halle gemeldet", place="Germany")
    b = lead("Drohbrief an Verein", ts=NOW - 40 * DAY, place="Germany")
    incidents.assign_new()
    with db._conn() as c:
        c.execute("INSERT INTO incident_drafts (incident_id, role, agent, payload, state, created_at)"
                  " VALUES (?, 'investigator', 'x', '{}', 'ready', ?)", (group_of(b), NOW))
    assert [x["incident_id"] for x in client.get("/api/agent/pins", headers=agent()).json()["items"]] == [group_of(a)]
    r = client.post("/api/agent/pins", headers=agent(), json={"items": [
        {"incident_id": i, "place": "Halle, DE", "url": "https://n.example/1"} for i in (group_of(a), group_of(b))]})
    assert [x["result"] for x in r.json()["results"]] == ["town", "refused"]
    pins = {x["id"]: x for x in client.get("/api/incidents/map").json()["incidents"]}
    assert pins[group_of(a)]["place"] == "Halle, DE" and pins[group_of(a)]["town_centre"]


def test_a_town_missing_offline_is_taken_from_nominatim_only_when_there_is_one(monkeypatch):
    import geolocate
    monkeypatch.setattr(geolocate, "from_place", lambda p: None)
    hit = {"class": "place", "type": "village", "name": "Kleinort", "lat": "51.0", "lon": "12.0"}
    monkeypatch.setattr(geolocate, "nominatim_search", lambda q, n: [hit])
    assert geolocate.town_of("Kleinort, DE")[:2] == (51.0, 12.0)
    monkeypatch.setattr(geolocate, "nominatim_search", lambda q, n: [hit, {**hit, "lat": "54.0"}])
    assert geolocate.town_of("Kleinort, DE") is None


def test_two_streets_are_pinned_only_where_they_meet(monkeypatch):
    far = {"Kreutzigerstraße": (52.5135, 13.4600), "Boxhagener Straße": (52.5300, 13.5000)}
    monkeypatch.setattr(incident_routes.geolocate, "nominatim_search",
                        lambda q, *a, **k: [dict(zip(("lat", "lon"), map(str, far[q.split(",")[0]])))])
    p = incident_routes.pin("Kreutzigerstraße and Boxhagener Straße, Berlin-Friedrichshain, DE", "racism", False)
    assert p["town_only"]


def test_a_draft_is_pinned_at_a_named_building_but_never_a_school(monkeypatch):
    def search(q, *a, **k):
        name = q.split(",")[0]
        typ = "school" if "School" in name else "place_of_worship"
        return [{"class": "amenity", "type": typ, "name": name, "lat": "52.5201", "lon": "13.4051"}]
    monkeypatch.setattr(incident_routes.geolocate, "nominatim_search", search)
    p = incident_routes.pin("Haus des Friedens, Berlin, DE", "racism", False)
    assert p == {"lat": 52.5201, "lon": 13.4051, "town_only": False}
    assert incident_routes.pin("Anna School, Berlin, DE", "racism", False)["town_only"]
    assert incident_routes.pin("Haus des Friedens, Berlin, DE", "racism", True)["town_only"]


def test_a_draft_place_missing_offline_is_pinned_at_the_village(monkeypatch):
    monkeypatch.setattr(incident_routes.geolocate, "nominatim_search", lambda q, *a, **k: [
        {"class": "place", "type": "village", "name": "Kleindorfszentbal\u00e1zs", "lat": "46.5883", "lon": "16.9195"}])
    p = incident_routes.pin("Kleindorfszentbal\u00e1zs, HU", "racism", False)
    assert p == {"lat": 46.5883, "lon": 16.9195, "town_only": True}


def test_a_district_is_not_taken_for_a_town(monkeypatch):
    import geolocate
    monkeypatch.setattr(geolocate, "from_place", lambda p: None)
    district = {"class": "boundary", "type": "administrative", "addresstype": "county",
                "name": "Grosskreis", "lat": "51.3", "lon": "8.3"}
    monkeypatch.setattr(geolocate, "nominatim_search", lambda q, n: [district])
    assert geolocate.town_of("Grosskreis, DE") is None
    monkeypatch.setattr(geolocate, "nominatim_search", lambda q, n: [{**district, "addresstype": "village"}])
    assert geolocate.town_of("Grosskreis, DE")[:2] == (51.3, 8.3)
