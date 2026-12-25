"""
Tests for Discrimination Map — far-right incident monitor (Germany).

Run from the project root:  python -m pytest -q tests
The self-check loop runs exactly this suite on each tick.
"""
import math
import os
import sys
import tempfile
import time

# Isolated temp DB so tests never touch real data.
_TMP = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
os.environ["DXMAP_DB_PATH"] = _TMP.name

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

from fastapi.testclient import TestClient  # noqa: E402
import app as app_module  # noqa: E402
import db  # noqa: E402
import geolocate  # noqa: E402
import lawref  # noqa: E402
import security  # noqa: E402
import pytest  # noqa: E402

db.init_db()


@pytest.fixture(autouse=True)
def _fresh_rate_limits():
    # The public write limits (backend/security.py) are per minute; tests
    # file many reports back to back from one TestClient address.
    security.limiter.reset()
    yield
client = TestClient(app_module.app)


# ---------------- geolocation ----------------


def _public_insert(**kw):
    """Insert like db.insert_report; a 'verified' row also gets a person's
    review, because the public map shows only human-verified rows."""
    rid = db.insert_report(**kw)
    if rid is not None and kw.get("status") == "verified":
        db.set_status(rid, "verified", edited_by="reviewer@dxmap-tests.example-org.dev", by_human=True)
    return rid

def test_gazetteer_hits_german_city():
    hit = geolocate.from_gazetteer("Hakenkreuz an Wand in Berlin gesprüht")
    assert hit is not None
    lat, lon, place = hit
    assert geolocate.in_germany(lat, lon)
    assert "Berlin" in place


def test_in_germany_bounding_box():
    assert geolocate.in_germany(52.52, 13.40)      # Berlin
    assert not geolocate.in_germany(51.5074, -0.1278)  # London -> outside DE


def test_gazetteer_miss_returns_none():
    assert geolocate.from_gazetteer("qwerty zxcvb noplace") is None


# ---------------- classifier (lawref) ----------------

def test_classify_flags_banned_symbol():
    v = lawref.classify("Neonazis zeigen Hakenkreuz und rufen Sieg Heil in Dortmund")
    assert v["relevant"] is True
    assert v["law_code"] == "StGB-86a"


def test_classify_ignores_unrelated_post():
    v = lawref.classify("Beautiful sunny morning walk along the river in Munich")
    assert v["relevant"] is False
    assert v["law_code"] is None


def test_classify_march_is_monitoring_not_crime():
    # A far-right march is relevant to monitor but not itself an offence.
    v = lawref.classify("Angekündigter Naziaufmarsch am Samstag in Leipzig")
    assert v["relevant"] is True
    assert v["law_code"] is None


# ---------------- reports API ----------------

def test_post_and_get_user_report_with_documentation():
    """
    A user submission has no verifiable `url`, so it defaults to 'pending' —
    held out of the public feed until an ADMIN/VERIFIER reviews it (the
    evidence-gated status policy).
    """
    payload = {
        "title": "Swastika on memorial",
        "reason": "Swastika sprayed on a memorial overnight",
        "evidence": "https://example.org/photo",
        "law": "StGB-86a",
        "impact": "Targeted the local Jewish community; deeply intimidating.",
        "category": "banned_symbol",
        "lat": 52.52, "lon": 13.40,
    }
    r = client.post("/api/reports", json=payload)
    assert r.status_code == 201
    body = r.json()
    assert body["status"] == "pending"

    reasons = [rep["reason"] for rep in client.get("/api/reports?all=true").json()["reports"]]
    assert "Swastika sprayed on a memorial overnight" not in reasons  # pending -> not public yet


def test_post_rejects_unknown_law_code():
    bad = {"title": "x", "reason": "something happened", "law": "StGB-9999",
           "lat": 52.5, "lon": 13.4}
    assert client.post("/api/reports", json=bad).status_code == 422


def test_post_rejects_bad_coordinates():
    bad = {"title": "x", "reason": "off the globe", "lat": 999, "lon": 0}
    assert client.post("/api/reports", json=bad).status_code == 422


def test_post_rejects_short_reason():
    bad = {"title": "x", "reason": "hi", "lat": 52.5, "lon": 13.4}
    assert client.post("/api/reports", json=bad).status_code == 422


# ---------------- laws / health / heartbeat ----------------

def test_laws_endpoint_returns_statutes():
    r = client.get("/api/laws")
    assert r.status_code == 200
    laws = r.json()["laws"]
    assert "StGB-86a" in laws and "title_en" in laws["StGB-86a"]


def test_health_endpoint_shape():
    r = client.get("/api/health")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok"
    assert "stats" in body and "sources" in body


def test_heartbeat_endpoint_shape():
    r = client.get("/api/heartbeat")
    assert r.status_code == 200
    assert "beat_count" in r.json()


# ---------------- security headers ----------------

def test_security_headers_present():
    r = client.get("/api/health")
    assert r.headers.get("x-content-type-options") == "nosniff"
    # Framing is guarded by CSP frame-ancestors (allowlisting the trusted
    # nabilvs.com case-study embed) — NOT X-Frame-Options, which has no
    # allowlist form and would block that embed outright.
    csp = r.headers.get("content-security-policy", "")
    assert "frame-ancestors" in csp
    assert "nabilvs.com" in csp
    assert "x-frame-options" not in {k.lower() for k in r.headers}
    assert "referrer-policy" in {k.lower() for k in r.headers}


# ---------------- auth / roles ----------------

def test_admin_login_and_create_verifier():
    db.create_user("admin@dxmap-tests.example-org.dev", "adminpass123", "ADMIN")
    admin = TestClient(app_module.app)
    r = admin.post("/api/auth/login", json={"email": "admin@dxmap-tests.example-org.dev", "password": "adminpass123"})
    assert r.status_code == 200
    assert r.json()["role"] == "ADMIN"

    r = admin.get("/api/auth/me")
    assert r.status_code == 200 and r.json()["email"] == "admin@dxmap-tests.example-org.dev"

    r = admin.post("/api/admin/users", json={
        "email": "verifier@dxmap-tests.example-org.dev", "password": "verifierpass123", "role": "VERIFIER"})
    assert r.status_code == 201

    verifier = TestClient(app_module.app)
    r = verifier.post("/api/auth/login", json={"email": "verifier@dxmap-tests.example-org.dev", "password": "verifierpass123"})
    assert r.status_code == 200 and r.json()["role"] == "VERIFIER"


def test_verifier_can_verify_but_not_delete_or_manage_users():
    verifier = TestClient(app_module.app)
    verifier.post("/api/auth/login", json={"email": "verifier@dxmap-tests.example-org.dev", "password": "verifierpass123"})

    rep = client.post("/api/reports", json={
        "title": "Verifier target", "reason": "verifier-target report for role test",
        "lat": 52.5, "lon": 13.4}).json()

    r = verifier.post(f"/api/admin/reports/{rep['id']}/rewrite", json={"title": "Rewritten", "reason": "Rewritten without names", "no_personal_data": True, "status": "verified"})
    assert r.status_code == 200

    assert verifier.delete(f"/api/admin/reports/{rep['id']}").status_code == 403
    assert verifier.get("/api/admin/users").status_code == 403


def test_wrong_password_rejected():
    r = client.post("/api/auth/login", json={"email": "admin@dxmap-tests.example-org.dev", "password": "wrong"})
    assert r.status_code == 401


def test_signup_requires_accepting_the_terms_and_there_is_no_social_login():
    """
    Volunteers sign up from the map's "Get involved" tab, and that must be an
    explicit acceptance of the Terms and Privacy Policy (the account starts
    with role NONE and no permissions until an ADMIN approves it). There is
    no social login unless the Google client settings are set.
    """
    anon = TestClient(app_module.app)
    r = anon.post("/api/auth/signup", json={"name": "X", "email": "x@example.dev", "password": "whatever123"})
    assert r.status_code == 422  # `accept` is required, so the route exists but refuses
    assert anon.get("/api/auth/google/login").status_code == 404
    assert anon.get("/api/auth/google/callback").status_code == 404


def test_admin_can_promote_invited_verifier_to_admin_and_back():
    admin = TestClient(app_module.app)
    admin.post("/api/auth/login", json={
        "email": "admin@dxmap-tests.example-org.dev", "password": "adminpass123"})
    r = admin.post("/api/admin/users", json={
        "email": "promote-test@dxmap-tests.example-org.dev", "password": "promotetest123", "role": "VERIFIER"})
    new_id = r.json()["id"]

    r = admin.patch(f"/api/admin/users/{new_id}", json={"role": "ADMIN"})
    assert r.status_code == 200 and r.json()["role"] == "ADMIN"

    r = admin.patch(f"/api/admin/users/{new_id}", json={"role": "VERIFIER"})
    assert r.status_code == 200 and r.json()["role"] == "VERIFIER"


def test_pending_report_visible_to_admin_not_public():
    rep = client.post("/api/reports", json={
        "title": "Pending visibility test", "reason": "pending visibility test reason",
        "lat": 52.5, "lon": 13.4}).json()
    assert rep["status"] == "pending"

    public_ids = [r["id"] for r in client.get("/api/reports?all=true").json()["reports"]]
    assert rep["id"] not in public_ids

    admin = TestClient(app_module.app)
    admin.post("/api/auth/login", json={
        "email": "admin@dxmap-tests.example-org.dev", "password": "adminpass123"})
    admin_ids = [r["id"] for r in admin.get("/api/admin/reports?status=pending").json()["reports"]]
    assert rep["id"] in admin_ids


def test_apply_endpoint_and_admin_listing():
    r = client.post("/api/apply", json={
        "name": "Test Volunteer", "email": "volunteer@dxmap-tests.example-org.dev",
        "interest": "translator", "message": "Happy to help translate."})
    assert r.status_code == 201

    assert client.get("/api/admin/applications").status_code == 401

    admin = TestClient(app_module.app)
    admin.post("/api/auth/login", json={
        "email": "admin@dxmap-tests.example-org.dev", "password": "adminpass123"})
    apps = admin.get("/api/admin/applications").json()["applications"]
    assert any(a["email"] == "volunteer@dxmap-tests.example-org.dev" for a in apps)


def test_scraped_lead_is_public_as_unchecked_and_in_place():
    """
    Agent-scraped items carry a real source `url`, so they enter as
    'unverified' leads (not 'pending'). Since 2026-11-15 the public map shows
    them, marked as not checked by a person. Since 2026-12-25 they are shown in
    place (the centre of the town the text names): only a reporter can choose
    to blur, and nobody filed these. An unchecked lead without a place stays
    off the public list; a people-filed 'pending' report stays off entirely.
    """
    new_id = db.insert_report(
        source="mastodon", external_id="test_scraped_1", title="Scraped test",
        body="scraped test body", url="https://example.social/@x/1",
        category="banned_symbol", reason="scraped test reason",
        lat=52.5200, lon=13.4000, place="Berlin",
    )
    assert new_id is not None
    public = {r["id"]: r for r in client.get("/api/reports?all=true&limit=5000").json()["reports"]}
    assert new_id in public
    pub = public[new_id]
    assert pub["status"] == "unverified" and not pub.get("human_verified")
    assert not pub.get("fuzzed") and (pub["lat"], pub["lon"]) == (52.5200, 13.4000)

    unlocated = db.insert_report(
        source="mastodon", external_id="test_scraped_2", title="Scraped, no place",
        body="b", url="https://example.social/@x/2", category="banned_symbol", reason="r",
    )
    pending = db.insert_report(
        source="user", external_id="test_user_pending", title="Filed by a person",
        body="b", url="", category="violence", reason="r", status="pending",
        lat=52.51, lon=13.41, place="Berlin",
    )
    public = {r["id"] for r in client.get("/api/reports?all=true&limit=5000").json()["reports"]}
    assert unlocated not in public and pending not in public

    reviewer = TestClient(app_module.app)
    reviewer.post("/api/auth/login", json={
        "email": "verifier@dxmap-tests.example-org.dev", "password": "verifierpass123"})
    listed = [r for r in reviewer.get("/api/reports?all=true").json()["reports"] if r["id"] == new_id][0]
    assert listed["status"] == "unverified"
    assert (listed["lat"], listed["lon"]) == (52.5200, 13.4000)


def test_sexual_violence_report_uses_wider_fuzz_radius(monkeypatch):
    # The offset is a keyed hash of the report id, so it is random per
    # database. Pin the key to make this run reproducible, and check several
    # reports instead of one: every pin must have moved, none may leave the
    # sensitive radius, and the wider radius must actually show up (some pin
    # beyond the 500 m default). The production fuzz is untouched.
    monkeypatch.setattr(db, "_FUZZ_SECRET", bytes(range(32)))
    ids = [
        _public_insert(
            source="mastodon", external_id=f"test_scraped_fuzz_{i}", title="Sensitive scraped test",
            body="sensitive", url=f"https://example.social/@x/fuzz{i}",
            category="sexual_violence", reason="sensitive scraped reason",
            lat=52.5200, lon=13.4000, place="Berlin", status="verified",
        )
        for i in range(12)
    ]
    feed = {r["id"]: r for r in client.get("/api/reports?all=true").json()["reports"]}
    dists_km = []
    for rid in ids:
        listed = feed[rid]
        assert listed["status"] == "verified"
        assert listed.get("fuzzed") is True
        dlat_km = (listed["lat"] - 52.52) * 111.32
        dlon_km = (listed["lon"] - 13.40) * 111.32 * math.cos(math.radians(52.52))
        dists_km.append((dlat_km ** 2 + dlon_km ** 2) ** 0.5)
    assert all(d > 0 for d in dists_km)  # the pin moved
    assert all(d <= app_module.SENSITIVE_FUZZ_RADIUS_M / 1000 + 0.01 for d in dists_km)  # stayed inside the radius
    assert max(dists_km) > app_module.DEFAULT_FUZZ_RADIUS_M / 1000  # wider than the default 500 m


def test_collected_pins_are_in_place_except_sensitive_ones(monkeypatch):
    # Owner decision 2026-12-25: in place unless a reporter chose to blur. Where
    # no reporter could choose, sexual violence and harassment stay blurred.
    monkeypatch.setattr(db, "_FUZZ_SECRET", bytes(range(32)))

    def add(tag, category):
        return _public_insert(
            source="mastodon", external_id=f"test_blur_all_{tag}", title="Blur all test",
            body="x", url=f"https://example.social/@x/{tag}", category=category,
            reason="blur all reason", lat=52.5200, lon=13.4000, place="Berlin", status="verified",
        )

    violence = add("violence", "violence")
    solidarity = add("solidarity", "solidarity_event")
    mixed = add("mixed", "solidarity_event,other")
    sensitive_mixed = add("sensitive", "solidarity_event,harassment")

    feed = {r["id"]: r for r in client.get("/api/reports?all=true").json()["reports"]}
    assert feed[sensitive_mixed].get("fuzzed") is True
    assert (feed[sensitive_mixed]["lat"], feed[sensitive_mixed]["lon"]) != (52.5200, 13.4000)
    for rid in (violence, mixed, solidarity):
        assert (feed[rid]["lat"], feed[rid]["lon"]) == (52.5200, 13.4000)
        assert not feed[rid].get("fuzzed")

    # Moderators still see the real place, so they can review it.
    reviewer = TestClient(app_module.app)
    reviewer.post("/api/auth/login", json={
        "email": "admin@dxmap-tests.example-org.dev", "password": "adminpass123"})
    seen = {r["id"]: r for r in reviewer.get("/api/reports?all=true").json()["reports"]}
    assert (seen[violence]["lat"], seen[violence]["lon"]) == (52.5200, 13.4000)


# ---------------- propose-a-symbol (Awareness tab) ----------------

def test_propose_symbol_reuses_applications_table():
    r = client.post("/api/propose-symbol", json={
        "description": "A specific hand gesture used at recent rallies, not covered in the guide.",
        "context": "Seen at a demonstration, on a livestream",
        "email": "tipster@dxmap-tests.example-org.dev",
    })
    assert r.status_code == 201

    admin = TestClient(app_module.app)
    admin.post("/api/auth/login", json={
        "email": "admin@dxmap-tests.example-org.dev", "password": "adminpass123"})
    apps = admin.get("/api/admin/applications").json()["applications"]
    match = [a for a in apps if a["email"] == "tipster@dxmap-tests.example-org.dev"]
    assert len(match) == 1
    assert match[0]["interest"] == "other"
    assert "[SYMBOL PROPOSAL]" in match[0]["message"]
    assert "hand gesture" in match[0]["message"]


def test_propose_symbol_email_optional_but_must_look_like_one():
    r = client.post("/api/propose-symbol", json={"description": "No email given for this tip at all."})
    assert r.status_code == 201

    bad = client.post("/api/propose-symbol", json={
        "description": "Has a malformed email attached to it.", "email": "not-an-email"})
    assert bad.status_code == 422


def test_propose_symbol_too_short_description_rejected():
    r = client.post("/api/propose-symbol", json={"description": "hi"})
    assert r.status_code == 422


# ---------------- self-edit via edit_token ----------------

def test_report_creation_returns_edit_token_not_leaked_in_listings():
    r = client.post("/api/reports", json={
        "title": "Edit-token test", "reason": "checking the edit token flow",
        "lat": 48.85, "lon": 2.35})
    body = r.json()
    assert "edit_token" in body and len(body["edit_token"]) > 10

    admin = TestClient(app_module.app)
    admin.post("/api/auth/login", json={
        "email": "admin@dxmap-tests.example-org.dev", "password": "adminpass123"})
    admin_rows = admin.get("/api/admin/reports").json()["reports"]
    assert all("edit_token" not in row for row in admin_rows)


def test_user_can_edit_own_pending_report_with_token():
    r = client.post("/api/reports", json={
        "title": "Original title", "reason": "original reason text here",
        "lat": 48.85, "lon": 2.35})
    body = r.json()
    rid, token = body["id"], body["edit_token"]

    bad = client.patch(f"/api/reports/{rid}", json={"edit_token": "wrong-token", "reason": "hacked"})
    assert bad.status_code == 403

    ok = client.patch(f"/api/reports/{rid}", json={"edit_token": token, "reason": "an edited reason text"})
    assert ok.status_code == 200

    admin = TestClient(app_module.app)
    admin.post("/api/auth/login", json={
        "email": "admin@dxmap-tests.example-org.dev", "password": "adminpass123"})
    row = next(r for r in admin.get("/api/admin/reports").json()["reports"] if r["id"] == rid)
    assert row["reason"] == "an edited reason text"


def test_own_pending_report_fetchable_by_edit_token():
    """
    A 'pending' report never appears in /api/reports (the public feed) —
    the edit_token is the only way the anonymous filer can see it on the
    map again, e.g. on a later visit. GET /api/reports/{id} must return it
    with the real (unfuzzed) coordinates when the token matches.
    """
    r = client.post("/api/reports", json={
        "title": "Findable via token", "reason": "checking own-report lookup",
        "lat": 48.85, "lon": 2.35})
    body = r.json()
    rid, token = body["id"], body["edit_token"]

    ok = client.get(f"/api/reports/{rid}", headers={"X-Edit-Token": token})
    assert ok.status_code == 200
    fetched = ok.json()
    assert fetched["id"] == rid
    assert fetched["status"] == "pending"
    assert (fetched["lat"], fetched["lon"]) == (48.85, 2.35)
    assert "edit_token" not in fetched


def test_own_report_lookup_rejects_wrong_token():
    r = client.post("/api/reports", json={
        "title": "Wrong token test", "reason": "checking rejection path",
        "lat": 48.85, "lon": 2.35})
    rid = r.json()["id"]
    resp = client.get(f"/api/reports/{rid}", params={"edit_token": "not-the-real-token"})
    assert resp.status_code == 403


def test_own_report_lookup_404s_for_unknown_id():
    resp = client.get("/api/reports/999999999", params={"edit_token": "whatever"})
    assert resp.status_code == 404


def test_user_cannot_edit_report_after_verification():
    r = client.post("/api/reports", json={
        "title": "Locks after review", "reason": "should lock after verification",
        "lat": 48.85, "lon": 2.35})
    body = r.json()
    rid, token = body["id"], body["edit_token"]

    admin = TestClient(app_module.app)
    admin.post("/api/auth/login", json={
        "email": "admin@dxmap-tests.example-org.dev", "password": "adminpass123"})
    r = admin.post(f"/api/admin/reports/{rid}/rewrite", json={"title": "Rewritten", "reason": "Rewritten without names", "no_personal_data": True, "status": "verified"})
    assert r.status_code == 200

    resp = client.patch(f"/api/reports/{rid}", json={"edit_token": token, "reason": "too late now"})
    assert resp.status_code == 409


def test_admin_can_edit_report_fields_directly():
    r = client.post("/api/reports", json={
        "title": "Admin edit test", "reason": "admin should be able to fix this",
        "lat": 48.85, "lon": 2.35})
    rid = r.json()["id"]

    assert client.patch(f"/api/admin/reports/{rid}/fields", json={"reason": "unauthorized edit"}).status_code == 401

    admin = TestClient(app_module.app)
    admin.post("/api/auth/login", json={
        "email": "admin@dxmap-tests.example-org.dev", "password": "adminpass123"})
    ok = admin.patch(f"/api/admin/reports/{rid}/fields", json={"reason": "corrected by admin"})
    assert ok.status_code == 200
    row = next(r for r in admin.get("/api/admin/reports").json()["reports"] if r["id"] == rid)
    assert row["reason"] == "corrected by admin"


# ---------------- report edit history (audit trail) ----------------

def test_self_edit_and_admin_edit_both_logged_to_history():
    r = client.post("/api/reports", json={
        "title": "History test", "reason": "original reason for history test",
        "lat": 48.85, "lon": 2.35})
    body = r.json()
    rid, token = body["id"], body["edit_token"]

    client.patch(f"/api/reports/{rid}", json={"edit_token": token, "reason": "self-edited reason"})

    admin = TestClient(app_module.app)
    admin.post("/api/auth/login", json={
        "email": "admin@dxmap-tests.example-org.dev", "password": "adminpass123"})
    admin.patch(f"/api/admin/reports/{rid}/fields", json={"reason": "admin-corrected reason"})
    r = admin.post(f"/api/admin/reports/{rid}/rewrite", json={"title": "Rewritten", "reason": "Rewritten without names", "no_personal_data": True, "status": "verified"})
    assert r.status_code == 200

    hist = admin.get(f"/api/admin/reports/{rid}/history").json()["history"]
    fields_changed = [h["field"] for h in hist]
    assert "reason" in fields_changed and "status" in fields_changed
    self_edits = [h for h in hist if h["edited_by"] == "self"]
    admin_edits = [h for h in hist if h["edited_by"] == "admin@dxmap-tests.example-org.dev"]
    assert len(self_edits) >= 1 and len(admin_edits) >= 2  # field edit + status change


def test_no_op_edit_does_not_write_history():
    r = client.post("/api/reports", json={
        "title": "No-op test", "reason": "unchanged reason text",
        "category": "racism", "lat": 48.85, "lon": 2.35})
    body = r.json()
    rid, token = body["id"], body["edit_token"]

    client.patch(f"/api/reports/{rid}", json={"edit_token": token, "category": "racism"})

    admin = TestClient(app_module.app)
    admin.post("/api/auth/login", json={
        "email": "admin@dxmap-tests.example-org.dev", "password": "adminpass123"})
    hist = admin.get(f"/api/admin/reports/{rid}/history").json()["history"]
    assert hist == []


def test_history_endpoint_requires_moderator_role():
    r = client.post("/api/reports", json={
        "title": "History auth test", "reason": "checking history endpoint auth",
        "lat": 48.85, "lon": 2.35})
    rid = r.json()["id"]
    assert client.get(f"/api/admin/reports/{rid}/history").status_code == 401


# ---------------- solidarity_event category ----------------

def test_solidarity_event_category_present_and_not_danger_coded():
    cats = client.get("/api/categories").json()["categories"]
    assert "solidarity_event" in cats
    assert cats["solidarity_event"]["color"] == "#FFD23F"


def test_solidarity_event_not_in_sensitive_fuzz_bucket():
    """
    Once verified, a solidarity event should show at full precision like any
    other non-sensitive category — it's a public event, not a harm lead, so
    the wide sensitive-category fuzz radius must never apply to it.
    """
    new_id = _public_insert(
        source="user", title="Solidarity rally", reason="counter-protest rally",
        category="solidarity_event", lat=52.5200, lon=13.4000, place="Berlin",
        status="verified",
    )
    listed = [r for r in client.get("/api/reports?all=true").json()["reports"] if r["id"] == new_id][0]
    assert listed.get("fuzzed") is not True
    assert (listed["lat"], listed["lon"]) == (52.5200, 13.4000)


# ---------------- legal pages ----------------

def test_privacy_and_terms_pages_served():
    assert client.get("/privacy").status_code == 200
    assert client.get("/terms").status_code == 200


# ---------------- server-side timeline (as_of) ----------------

def test_as_of_filters_reports_by_timestamp():
    """Server-side `as_of` returns only reports with created_at <= as_of."""
    # Create a report with a known timestamp
    now = int(time.time())
    past = now - 86400  # 1 day ago
    
    # Insert an old report directly with a known timestamp (status=verified so it appears in public feed)
    old_id = _public_insert(
        source="mastodon", external_id="test_old", title="Old report", reason="old test",
        category="racism", lat=52.5, lon=13.4, place="Berlin",
        url="https://example.social/@x/old",
        created_at=past,
        status="verified",
    )
    # Insert a new report
    new_id = _public_insert(
        source="mastodon", external_id="test_new", title="New report", reason="new test",
        category="racism", lat=52.5, lon=13.4, place="Berlin",
        url="https://example.social/@x/new",
        created_at=now,
        status="verified",
    )
    assert old_id is not None and new_id is not None
    
    # as_of = past should only return the old report
    past_reports = client.get(f"/api/reports?as_of={past}").json()["reports"]
    past_ids = [r["id"] for r in past_reports]
    assert old_id in past_ids
    assert new_id not in past_ids
    
    # as_of = now should return both
    all_reports = client.get(f"/api/reports?as_of={now}").json()["reports"]
    all_ids = [r["id"] for r in all_reports]
    assert old_id in all_ids
    assert new_id in all_ids
    
    # as_of = past - 1 should return empty
    empty = client.get(f"/api/reports?as_of={past - 1}").json()["reports"]
    assert len(empty) == 0


def test_as_of_combines_with_all_flag():
    """`as_of` works together with `all=true` (includes unlocated)."""
    now = int(time.time())
    old_id = _public_insert(
        source="user", title="Unlocated old", reason="unlocated old test",
        category="racism", lat=None, lon=None, place="",
        created_at=now - 86400,
        status="verified",  # so it appears in public feed
    )
    assert old_id is not None
    
    # all=true with as_of should include unlocated reports
    reports = client.get(f"/api/reports?all=true&as_of={now}").json()["reports"]
    ids = [r["id"] for r in reports]
    assert old_id in ids
    
    # all=false with as_of should NOT include unlocated reports
    reports = client.get(f"/api/reports?all=false&as_of={now}").json()["reports"]
    ids = [r["id"] for r in reports]
    assert old_id not in ids


# ---------------- new broader taxonomy categories ----------------

def test_new_categories_present_in_api():
    """The expanded taxonomy categories appear in /api/categories."""
    cats = client.get("/api/categories").json()["categories"]
    # Germany-specific (existing)
    assert "arson" in cats
    assert "banned_symbol" in cats
    assert "incitement" in cats
    # Broader taxonomy (new)
    assert "racism" in cats
    assert "islamophobia" in cats
    assert "antisemitism" in cats
    assert "homophobia_transphobia" in cats
    assert "neo_nazi" in cats
    assert "xenophobia" in cats
    assert "sexual_violence" in cats
    assert "harassment" in cats
    assert "other" in cats
    # Solidarity event
    assert "solidarity_event" in cats


def test_sensitive_categories_use_wide_fuzz_even_verified():
    """
    sexual_violence and harassment reports use the wider fuzz radius
    even when verified — they should never show a tight pin.
    """
    for i, cat in enumerate(("sexual_violence", "harassment")):
        new_id = _public_insert(
            source="mastodon", external_id=f"test_{cat}", title="Sensitive test",
            body="sensitive", url=f"https://example.social/@x/{i+10}",
            category=cat, reason=f"test {cat} reason",
            lat=52.5200, lon=13.4000, place="Berlin",
            status="verified",
        )
        assert new_id is not None
        listed = [r for r in client.get("/api/reports?all=true").json()["reports"] if r["id"] == new_id][0]
        assert listed.get("fuzzed") is True
        dist_km = (((listed["lat"] - 52.52) * 111.32) ** 2 + ((listed["lon"] - 13.40) * 111.32 * 0.6129) ** 2) ** 0.5
        # Inside the 5 km disc. (The offset is keyed with a random per-install
        # secret now, so how far INSIDE the disc a given report lands is not
        # fixed: see the distribution test below.)
        assert dist_km <= 5.05


def test_wide_blur_moves_most_pins_well_beyond_the_default_radius():
    """Uniform over a 5 km disc: P(offset > 1 km) = 1 - (1/5)^2 = 96%."""
    import math
    far = 0
    for rid in range(10_000, 10_300):
        lat, lon = db.fuzz_coords(rid, 52.52, 13.40, radius_m=5000)
        km = math.hypot((lat - 52.52) * 111.32, (lon - 13.40) * 111.32 * math.cos(math.radians(52.52)))
        assert km <= 5.05
        far += km > 1.0
    assert far / 300 > 0.90


def test_new_category_reports_work_end_to_end():
    """User can file a report with a new taxonomy category and it's stored correctly."""
    payload = {
        "title": "Racism incident",
        "reason": "Racial slur shouted at commuter on tram",
        "evidence": "https://example.org/photo",
        "law": "",
        "impact": "Targeted individual reported lasting distress",
        "category": "racism",
        "lat": 52.52, "lon": 13.40,
    }
    r = client.post("/api/reports", json=payload)
    assert r.status_code == 201
    body = r.json()
    assert body["status"] == "pending"  # no url -> pending
    
    # Admin can verify it
    admin = TestClient(app_module.app)
    admin.post("/api/auth/login", json={
        "email": "admin@dxmap-tests.example-org.dev", "password": "adminpass123"})
    r = admin.post(f"/api/admin/reports/{body['id']}/rewrite", json={"title": "Rewritten", "reason": "Rewritten without names", "no_personal_data": True, "status": "verified"})
    assert r.status_code == 200
    
    # Now it appears in public feed
    listed = [r for r in client.get("/api/reports?all=true").json()["reports"] if r["id"] == body["id"]]
    assert len(listed) == 1
    assert listed[0]["category"] == "racism"
    assert listed[0]["status"] == "verified"


# ---------------- rate limiting ----------------
# Kept last in the file on purpose: it permanently trips the module-level
# login rate limiter for the test IP, so anything after it that tries to
# log in would get 429'd instead of the response it expects.

def test_login_rate_limited_after_repeated_attempts():
    rl_client = TestClient(app_module.app)
    statuses = []
    for _ in range(35):
        resp = rl_client.post("/api/auth/login", json={
            "email": "admin@dxmap-tests.example-org.dev", "password": "wrong-password"})
        statuses.append(resp.status_code)
    assert 429 in statuses
    assert statuses.count(401) <= 30  # the 401s stop once the limiter kicks in


