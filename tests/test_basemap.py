"""The map background is fetched by this server, never by the visitor's browser."""
import pytest
from fastapi.testclient import TestClient

import app as appmod
import basemap
import security


@pytest.fixture()
def client(monkeypatch):
    calls = []

    async def fake(path):
        calls.append(path)
        if path == "styles/dark":
            return 200, b'{"glyphs":"https://tiles.openfreemap.org/fonts/{fontstack}/{range}.pbf"}'
        if path.startswith("planet/x/0"):
            return 204, b""
        if path.startswith("planet/x/9"):
            return 500, b"boom"
        return 200, b"bytes"

    monkeypatch.setattr(basemap, "fetch_upstream", fake)
    monkeypatch.setattr(security.limiter, "hit", lambda *a, **k: False)
    basemap.reset_cache()
    with TestClient(appmod.app) as c:
        c.calls = calls
        yield c
    basemap.reset_cache()


def test_style_points_back_at_this_server_and_is_cached(client):
    for _ in range(2):
        r = client.get("/tiles/map/styles/dark")
        assert r.status_code == 200
        assert "openfreemap" not in r.text
        assert "http://testserver/tiles/map/fonts/{fontstack}" in r.text
    assert client.calls == ["styles/dark"]


@pytest.mark.parametrize("path", [
    "planet",
    "planet/20261220_080001_pt/3/4/2.pbf",
    "fonts/Noto%20Sans%20Regular/0-255.pbf",
    "sprites/ofm_f384/ofm@2x.png",
    "natural_earth/ne2sr/1/0/0.png",
])
def test_files_the_styles_use(client, path):
    assert client.get(f"/tiles/map/{path}").status_code == 200


@pytest.mark.parametrize("path", [
    "styles/other", "planet/../../etc/passwd", "planet/x/1/1/1.pbf?u=1/..", "fonts/Evil/0-255.pbf",
    "sprites/ofm_f384/ofm.exe", "https://example.com",
])
def test_nothing_else_is_fetched(client, path):
    r = client.get(f"/tiles/map/{path}")
    assert r.status_code in (404, 200)
    assert all(basemap.match(p) for p in client.calls)


def test_empty_and_failed_tiles(client):
    assert client.get("/tiles/map/planet/x/0/0/0.pbf").status_code == 204
    assert client.get("/tiles/map/planet/x/9/0/0.pbf").status_code == 502


def test_browser_policy_names_no_map_host(client):
    assert "openfreemap" not in client.get("/").headers["content-security-policy"]
