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


def submit(iid, d=None, who="hermes-1"):
    return client.post("/api/agent/drafts", headers=agent(who), json={"incident_id": iid, "draft": d or draft()})


def check(iid, did, verdict="supported", who="hermes-2"):
    return client.post("/api/agent/checks", headers=agent(who), json={
        "incident_id": iid, "draft_id": did, "verdict": verdict, "notes": "Opened the page, facts match.",
        "opened": ["https://news.example/halle"]})


def gate(iid, **body):
    return client.post(f"/api/gate/incidents/{iid}", headers=GATE, json=body)


def published(d=None):
    iid = candidate()["incident_id"]
    did = submit(iid, d).json()["draft_id"]
    check(iid, did)
    r = gate(iid, action="approve", draft_id=did)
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


# ---- chunks and agents ----------------------------------------------------- #

def test_the_same_chunk_twice_adds_nothing_and_stays_private():
    first, again = candidate(), candidate()
    assert first["result"] == "queued" and again["result"] == "already_given"
    assert again["incident_id"] == first["incident_id"]
    assert listed()["total"] == 0
    assert client.get(f"/api/incidents/{first['incident_id']}").status_code == 404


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


def test_agent_cannot_reach_the_gate_or_mark_human_verified():
    iid = candidate()["incident_id"]
    did = submit(iid).json()["draft_id"]
    r = client.post(f"/api/gate/incidents/{iid}", headers=agent(), json={"action": "approve", "draft_id": did})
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
    assert gate(iid, action="approve", draft_id=did).status_code == 409
    assert check(iid, did, who="hermes-1").status_code == 409       # its own author
    check(iid, did, verdict="not_supported")
    assert gate(iid, action="approve", draft_id=did).status_code == 409


def test_serious_incidents_need_two_publishers():
    iid = candidate()["incident_id"]
    same = [dict(url=f"https://news.example/{i}", publisher="N1", title="Title", supports="All of it") for i in range(2)]
    did = submit(iid, draft(serious=True, sources=same)).json()["draft_id"]
    check(iid, did)
    assert gate(iid, action="approve", draft_id=did).status_code == 409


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
    assert client.post("/api/agent/tasks", headers=agent()).json()["tasks"] == []
    assert gate(iid, action="return", draft_id=did, note="The date is not in the source").status_code == 200
    t = client.post("/api/agent/tasks", headers=agent()).json()["tasks"][0]
    assert t["incident_id"] == iid and t["returned_because"] == "The date is not in the source"


def test_merge_keeps_every_link_and_can_be_undone():
    a = lead("Arson attack on mosque in Halle")
    incidents.assign_new()
    iid = published()
    assert listed()["total"] == 2
    assert gate(group_of(a), action="merge", into=iid).status_code == 200
    assert listed()["total"] == 1
    merged = client.get(f"/api/incidents/{group_of(a)}").json()      # the old address still works
    assert merged["id"] == iid and len(merged["leads"]) == 1 and len(merged["sources"]) == 1
    assert gate(iid, action="merge", into=group_of(a)).status_code == 404    # no loop
    assert gate(group_of(a), action="restore").status_code == 200
    assert listed()["total"] == 2


# ---- locations ------------------------------------------------------------- #

def test_investigated_places_are_exact_except_homes_and_shelters():
    x = client.get(f"/api/incidents/{published()}").json()
    assert (x["lat"], x["lon"], x["fuzzed"]) == (51.4825, 11.9701, False)
    iid = candidate(title="Fire at asylum housing")["incident_id"]
    did = submit(iid, draft(private_place=True)).json()["draft_id"]
    check(iid, did)
    gate(iid, action="approve", draft_id=did)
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
    uid = db.create_user("m@example.org", "pass-word-12345", "VERIFIER")
    mod = TestClient(app_module.app)
    mod.cookies.set("dxmap_session", db.create_session(uid))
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
