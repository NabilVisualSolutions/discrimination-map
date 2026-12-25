#!/usr/bin/env python3
"""
Look up the pins of waiting drafts again: the street where the place names one,
else the town. For drafts written before the lookup knew streets.

Only drafts that wait at the gate or with the volunteers, and only those whose
pin the map looked up itself (`town_only`). A pin an agent gave stays, and text
is never touched. Without --apply it only shows what would change.

On the server, from the project folder (the image does not contain scripts/):

    docker compose exec -T map python - < scripts/repin_drafts.py
    docker compose exec -T map python - --apply < scripts/repin_drafts.py
"""
from __future__ import annotations

import json
import os
import sys

for folder in ("/app/backend", os.path.join(os.getcwd(), "backend")):
    if os.path.isdir(folder):
        sys.path.insert(0, folder)

import db  # noqa: E402
import incident_routes  # noqa: E402


def repin(apply: bool) -> int:
    with db._conn() as conn:
        rows = [dict(r) for r in conn.execute(
            "SELECT id, incident_id, payload FROM incident_drafts"
            " WHERE role = 'investigator' AND state IN ('open', 'ready') ORDER BY id")]
    changed = 0
    for r in rows:
        p = json.loads(r["payload"])
        if not p.get("town_only"):
            continue
        try:
            new = incident_routes.pin(p["place"], p["category"], bool(p.get("private_place")))
        except ValueError as e:
            print(f"{r['incident_id']}: LEFT ALONE, {e}")
            continue
        if p.get("private_place") and new["lat"] is not None:
            new["lat"], new["lon"] = incident_routes.geolocate.coarsen(new["lat"], new["lon"])
        if all(p.get(k) == v for k, v in new.items()):
            print(f"{r['incident_id']}: same, {p['place']}")
            continue
        print(f"{r['incident_id']}: {p['lat']},{p['lon']} -> {new['lat']},{new['lon']}"
              f" ({'town' if new['town_only'] else 'street'}) {p['place']}")
        changed += 1
        if apply:
            with db._conn() as conn:        # one short write each: a lookup may take seconds
                conn.execute("UPDATE incident_drafts SET payload = ? WHERE id = ? AND state IN ('open', 'ready')",
                             (json.dumps({**p, **new}, ensure_ascii=False), r["id"]))
    print(f"{changed} pin(s) {'changed' if apply else 'would change'}")
    return changed


if __name__ == "__main__":
    repin("--apply" in sys.argv[1:])
