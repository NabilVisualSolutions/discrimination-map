"""
Same-origin proxy for the vector basemap: GET /tiles/map/<path>

Why: the map used to load its background straight from tiles.openfreemap.org,
so that service saw the IP address of every visitor. Now the browser only talks
to this server, which fetches the public files and caches them. No visitor
header, cookie or address is forwarded.

Only the file shapes the two map styles use are served (ALLOWED below); any
other path is a 404, so this cannot be used to fetch anything else.
"""
from __future__ import annotations

import asyncio
import collections
import os
import re
import time

import httpx
from fastapi import APIRouter, HTTPException, Request, Response

import security

UPSTREAM = "https://tiles.openfreemap.org"
USER_AGENT = "dxmap-tile-proxy/1.0 (+https://map.nabilvs.com/privacy; contact via site imprint)"
TIMEOUT = httpx.Timeout(10.0, connect=3.0)
MAX_BYTES = 4 * 1024 * 1024  # the largest vector tiles and sprite sheets stay well below this
CACHE_MAX_BYTES = 96 * 1024 * 1024
TTL = 24 * 3600

_N = r"\d{1,8}"
_FONT = r"Noto Sans (?:Regular|Bold|Italic)"
# pattern -> (media type, is JSON that names the upstream host)
ALLOWED: list[tuple[re.Pattern[str], str, bool]] = [
    (re.compile(r"styles/(?:dark|positron)"), "application/json", True),
    (re.compile(r"planet"), "application/json", True),
    (re.compile(rf"planet/[0-9a-z_]{{1,40}}/{_N}/{_N}/{_N}\.pbf"), "application/x-protobuf", False),
    (re.compile(rf"fonts/{_FONT}(?:,{_FONT}){{0,2}}/{_N}-{_N}\.pbf"), "application/x-protobuf", False),
    (re.compile(r"sprites/ofm_f\d{1,6}/ofm(?:@2x)?\.json"), "application/json", False),
    (re.compile(r"sprites/ofm_f\d{1,6}/ofm(?:@2x)?\.png"), "image/png", False),
    (re.compile(rf"natural_earth/ne2sr/{_N}/{_N}/{_N}\.png"), "image/png", False),
]

router = APIRouter()
_cache: "collections.OrderedDict[str, tuple[float, int, bytes]]" = collections.OrderedDict()
_cache_bytes = 0
_sem: "tuple[int, asyncio.Semaphore] | None" = None


def match(path: str) -> "tuple[str, bool] | None":
    for pattern, media, rewrite in ALLOWED:
        if pattern.fullmatch(path):
            return media, rewrite
    return None


def reset_cache() -> None:
    global _cache_bytes
    _cache.clear()
    _cache_bytes = 0


def _put(path: str, status: int, body: bytes) -> None:
    global _cache_bytes
    old = _cache.pop(path, None)
    if old:
        _cache_bytes -= len(old[2])
    _cache[path] = (time.time() + TTL, status, body)
    _cache_bytes += len(body)
    while _cache and _cache_bytes > CACHE_MAX_BYTES:
        _cache_bytes -= len(_cache.popitem(last=False)[1][2])


def _semaphore() -> asyncio.Semaphore:
    global _sem
    loop = id(asyncio.get_running_loop())
    if _sem is None or _sem[0] != loop:
        _sem = (loop, asyncio.Semaphore(24))
    return _sem[1]


async def fetch_upstream(path: str) -> tuple[int, bytes]:
    """The only network call: fixed host, fixed headers, no redirects, bounded size."""
    async with httpx.AsyncClient(timeout=TIMEOUT, follow_redirects=False, trust_env=False) as client:
        async with client.stream("GET", f"{UPSTREAM}/{path}", headers={"User-Agent": USER_AGENT}) as r:
            buf = bytearray()
            async for chunk in r.aiter_bytes():
                buf += chunk
                if len(buf) > MAX_BYTES:
                    raise ValueError("file too large")
            return r.status_code, bytes(buf)


def _origin(request: Request) -> str:
    """MapLibre needs absolute addresses. In production that is the public URL,
    because behind the reverse proxy the request itself looks like plain http."""
    if os.environ.get("DXMAP_ENV", "prod") == "dev":
        return str(request.base_url).rstrip("/")
    return os.environ.get("DXMAP_PUBLIC_URL", "https://map.nabilvs.com").rstrip("/")


@router.get("/tiles/map/{path:path}")
async def basemap(path: str, request: Request) -> Response:
    ip = security.client_ip(request)
    # A map pan asks for many small files, so the limits are wider than for forms.
    if security.limiter.hit(f"map:{ip}", 1500, 60) or security.limiter.hit(f"map-h:{ip}", 20000, 3600):
        raise HTTPException(status_code=429, detail=security.TOO_MANY)
    found = match(path)
    if not found:
        raise HTTPException(status_code=404, detail="no such file")
    media, rewrite = found
    hit = _cache.get(path)
    if hit and hit[0] > time.time():
        _, status, body = hit
    else:
        async with _semaphore():
            try:
                status, body = await fetch_upstream(path)
            except Exception:  # timeout, DNS, oversize: do not leak details
                raise HTTPException(status_code=502, detail="map source unavailable") from None
        # 204/404 are normal for empty sea tiles and unused glyph ranges.
        if status in (200, 204, 404):
            _put(path, status, body)
    if status in (204, 404):
        return Response(status_code=status)
    if status != 200:
        raise HTTPException(status_code=502, detail="map source unavailable")
    if rewrite:
        body = body.replace(UPSTREAM.encode(), f"{_origin(request)}/tiles/map".encode())
    return Response(content=body, media_type=media, headers={"Cache-Control": f"public, max-age={TTL}"})
