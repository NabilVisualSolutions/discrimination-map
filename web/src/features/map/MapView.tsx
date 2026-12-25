import { useEffect, useMemo, useRef, useState } from "react"
import maplibregl from "maplibre-gl"
import "maplibre-gl/dist/maplibre-gl.css"
import { useTranslation } from "react-i18next"
import type { MapEntry } from "../../lib/incidents"
import { KINDS, kindOf, type Kind } from "../../lib/kinds"
import { CERTAINTIES, certaintyOf, type Certainty } from "../../lib/certainty"
import { markSvg, type MarkColors } from "../../lib/marks"
import type { Theme } from "../../lib/theme"
// Arabic, Hebrew and Persian place names need this plugin, or MapLibre draws
// their letters unjoined and in the wrong order. Served from our own origin
// (hashed asset), loaded lazily the first time a right-to-left label shows.
import rtlTextUrl from "../../../node_modules/@mapbox/mapbox-gl-rtl-text/dist/mapbox-gl-rtl-text.js?url" // package "exports" hides dist/

if (maplibregl.getRTLTextPluginStatus() === "unavailable") {
  maplibregl.setRTLTextPlugin(rtlTextUrl, true).catch(() => {
    /* labels still render, only unshaped; never break the map for this */
  })
}

// One pin per incident. Pins that would overlap are gathered into a ring whose
// segments show the kinds inside it, with the number in the middle. No lines
// between pins: nearness on the map does not mean the events are linked.

// Both styles come through our own server (backend/basemap.py), so the map
// provider never sees a visitor's address.
const styleFor = (theme: Theme) => `${window.location.origin}/tiles/map/styles/${theme === "light" ? "positron" : "dark"}`

/** The palette lives in theme.css; the map needs the resolved values. */
function token(name: string): string {
  return getComputedStyle(document.documentElement).getPropertyValue(name).trim()
}
const markColors = (kind: Kind): MarkColors => ({
  kind: token(`--kind-${kind}`),
  ground: token("--paper"),
  ink: token("--ink"),
  kindInk: token("--kind-ink"),
})

function tintBasemap(m: maplibregl.Map) {
  const set = (id: string, prop: string, v: string) => {
    if (m.getLayer(id)) m.setPaintProperty(id, prop, v)
  }
  const land = token("--map-land")
  const water = token("--map-water")
  set("background", "background-color", land)
  set("water", "fill-color", water)
  set("waterway", "line-color", water)
  for (const id of ["boundary_state", "boundary_country_z0-4", "boundary_country_z5-", "boundary_2", "boundary_3"]) {
    set(id, "line-color", token("--map-border"))
  }
  for (const l of m.getStyle().layers) {
    if (l.type !== "symbol" || !/^(place|label)_/.test(l.id)) continue
    set(l.id, "text-color", token("--map-label"))
    set(l.id, "text-halo-color", land)
  }
}

const imageName = (kind: Kind, certainty: Certainty) => `mark-${kind}-${certainty}`
const PX = 64 // bitmap size, drawn at pixelRatio 2

/** Draw the 18 marks (kind x certainty) as bitmaps and hand them to the map. */
function addMarks(m: maplibregl.Map) {
  for (const kind of KINDS) {
    for (const certainty of CERTAINTIES) {
      const svg = markSvg(kind, certainty, markColors(kind), PX)
      const img = new Image()
      img.onload = () => {
        const name = imageName(kind, certainty)
        // The map may be gone, or restyled, by the time the image decodes.
        if (!m.getStyle()) return
        if (m.hasImage(name)) m.removeImage(name)
        m.addImage(name, img, { pixelRatio: 2 })
      }
      img.src = "data:image/svg+xml;charset=utf-8," + encodeURIComponent(svg)
    }
  }
}

/** A ring split by kind, with the number of incidents inside. */
function ringSvg(counts: [Kind, number][], total: number): string {
  const size = total < 10 ? 46 : total < 100 ? 54 : 62
  const c = size / 2
  const r = c - 6
  const len = 2 * Math.PI * r
  let at = 0
  const arcs = counts
    .map(([kind, n]) => {
      const part = (n / total) * len
      const arc = `<circle cx="${c}" cy="${c}" r="${r}" fill="none" stroke-width="7" style="stroke:var(--kind-${kind})" stroke-dasharray="${part} ${len - part}" stroke-dashoffset="${-at}" transform="rotate(-90 ${c} ${c})"/>`
      at += part
      return arc
    })
    .join("")
  return `<svg width="${size}" height="${size}" viewBox="0 0 ${size} ${size}" aria-hidden="true"><circle cx="${c}" cy="${c}" r="${r + 3.5}" style="fill:var(--paper-2)"/>${arcs}<text x="${c}" y="${c}" text-anchor="middle" dominant-baseline="central" style="fill:var(--ink)" font-size="15" font-weight="700">${total}</text></svg>`
}

const CLUSTER_MAX_ZOOM = 15
/** Pins closer than this (degrees, about 2 km) count as the same place. */
const SAME_PLACE = 0.02

export function MapView({
  reports,
  onSelect,
  onSelectMany,
  onReportAt,
  focus,
  selectedId,
  theme,
}: {
  reports: MapEntry[]
  onSelect: (r: MapEntry) => void
  /** Several incidents share the clicked place: town centres stack exactly. */
  onSelectMany: (ids: number[]) => void
  onReportAt?: (lat: number, lon: number) => void
  focus?: { lon: number; lat: number; zoom: number } | null
  selectedId?: number | null
  theme: Theme
}) {
  const { t } = useTranslation()
  const ref = useRef<HTMLDivElement>(null)
  const map = useRef<maplibregl.Map | null>(null)
  const [styleReady, setStyleReady] = useState(false)
  const fitted = useRef(false)
  const reportsRef = useRef(reports)
  reportsRef.current = reports
  const cb = useRef({ onSelect, onSelectMany, onReportAt, t })
  cb.current = { onSelect, onSelectMany, onReportAt, t }
  const selRef = useRef(selectedId ?? null)
  selRef.current = selectedId ?? null
  const themeRef = useRef(theme)
  themeRef.current = theme

  const pointFC = useMemo<GeoJSON.FeatureCollection>(
    () => ({
      type: "FeatureCollection",
      features: reports
        .filter((r) => r.lat != null && r.lon != null)
        .map((r) => ({
          type: "Feature",
          geometry: { type: "Point", coordinates: [r.lon as number, r.lat as number] },
          properties: { id: r.id, kind: kindOf(r.category), certainty: certaintyOf(r) },
        })),
    }),
    [reports]
  )
  const dataRef = useRef(pointFC)
  dataRef.current = pointFC

  useEffect(() => {
    if (!ref.current || map.current) return
    const m = new maplibregl.Map({
      container: ref.current,
      style: styleFor(themeRef.current),
      center: [12, 51], // Europe first (owner decision 2026-11-15)
      zoom: 3.2,
      attributionControl: { compact: true, customAttribution: '<a href="/impressum">Impressum / Legal notice</a> | Icons: Lucide (ISC)' },
      renderWorldCopies: false,
      dragRotate: false,
      pitchWithRotate: false,
    })
    map.current = m
    m.touchZoomRotate.disableRotation()
    if (import.meta.env.DEV) (window as unknown as { __dxmap?: maplibregl.Map }).__dxmap = m // dev-only handle for browser tests
    m.addControl(new maplibregl.NavigationControl({ showCompass: false }), "top-right")
    // Location is asked for only when the visitor presses this button.
    m.addControl(new maplibregl.GeolocateControl({ trackUserLocation: false }), "top-right")

    // Sources and layers: on every style load (start and theme change).
    const install = () => {
      tintBasemap(m)
      addMarks(m)
      const sum = (kind: Kind) => ["+", ["case", ["==", ["get", "kind"], kind], 1, 0]]
      m.addSource("reports", {
        type: "geojson",
        data: dataRef.current,
        cluster: true,
        clusterRadius: 44,
        clusterMaxZoom: CLUSTER_MAX_ZOOM,
        clusterProperties: Object.fromEntries(KINDS.map((k) => [k, sum(k)])),
      })
      // ring around the open incident
      m.addLayer({
        id: "selected",
        type: "circle",
        source: "reports",
        filter: ["==", ["get", "id"], selRef.current ?? -1],
        paint: { "circle-color": "rgba(0,0,0,0)", "circle-radius": 22, "circle-stroke-width": 3, "circle-stroke-color": token("--cyan") },
      })
      m.addLayer({
        id: "point",
        type: "symbol",
        source: "reports",
        filter: ["!", ["has", "point_count"]],
        layout: {
          "icon-image": ["concat", "mark-", ["get", "kind"], "-", ["get", "certainty"]],
          "icon-size": ["interpolate", ["linear"], ["zoom"], 2, 0.75, 8, 1],
          "icon-allow-overlap": true,
          "icon-ignore-placement": true,
        },
      })
      setStyleReady(true)
    }
    m.on("style.load", install)

    // Cluster rings are real buttons, so they work with a keyboard too.
    const rings = new Map<string, maplibregl.Marker>()
    const openCluster = async (id: number, total: number, at: [number, number]) => {
      const src = m.getSource("reports") as maplibregl.GeoJSONSource
      const leaves = await src.getClusterLeaves(id, Math.min(total, 500), 0)
      const coords = leaves.map((f) => (f.geometry as GeoJSON.Point).coordinates)
      const spread = [0, 1].map((i) => Math.max(...coords.map((c) => c[i])) - Math.min(...coords.map((c) => c[i])))
      if (spread[0] < SAME_PLACE && spread[1] < SAME_PLACE) {
        cb.current.onSelectMany(leaves.map((f) => f.properties!.id as number))
        return
      }
      const zoom = await src.getClusterExpansionZoom(id)
      m.easeTo({ center: at, zoom: Math.min(zoom, CLUSTER_MAX_ZOOM + 1) })
    }
    const drawRings = () => {
      if (!m.getSource("reports") || !m.isSourceLoaded("reports")) return
      const seen = new Set<string>()
      for (const f of m.querySourceFeatures("reports")) {
        const p = f.properties
        if (!p?.cluster) continue
        const at = (f.geometry as GeoJSON.Point).coordinates as [number, number]
        const counts = KINDS.map((k) => [k, Number(p[k])] as [Kind, number]).filter(([, n]) => n > 0)
        // Ids are reused when the data changes, so the content is part of the key.
        const key = `${p.cluster_id}:${counts.join()}:${at.join()}`
        if (seen.has(key)) continue
        seen.add(key)
        if (rings.has(key)) continue
        const el = document.createElement("button")
        el.type = "button"
        el.className = "ring"
        el.setAttribute("aria-label", cb.current.t("map.cluster", { n: p.point_count }))
        el.innerHTML = ringSvg(counts, Number(p.point_count)) // numbers and our own class names only
        el.addEventListener("click", (e) => {
          e.stopPropagation()
          void openCluster(Number(p.cluster_id), Number(p.point_count), at)
        })
        rings.set(key, new maplibregl.Marker({ element: el }).setLngLat(at).addTo(m))
      }
      for (const [key, marker] of rings) {
        if (!seen.has(key)) {
          marker.remove()
          rings.delete(key)
        }
      }
    }
    m.on("render", drawRings)

    m.on("load", () => {
      // phones: start the attribution collapsed to its (i) button
      if (matchMedia("(max-width: 899px)").matches) {
        const at = m.getContainer().querySelector(".maplibregl-ctrl-attrib")
        at?.classList.remove("maplibregl-compact-show")
        at?.removeAttribute("open")
      }
      m.on("click", "point", (e) => {
        const ids = [...new Set((e.features ?? []).map((f) => f.properties.id as number))]
        const hits = ids.flatMap((id) => reportsRef.current.find((x) => x.id === id) ?? [])
        if (hits.length === 0) return
        const near = (a: number | null, b: number | null) => Math.abs(a! - b!) < SAME_PLACE
        const same = hits.filter((h) => near(h.lat, hits[0].lat) && near(h.lon, hits[0].lon))
        if (same.length > 1) cb.current.onSelectMany(same.map((h) => h.id))
        else cb.current.onSelect(hits[0])
      })
      m.on("mouseenter", "point", () => (m.getCanvas().style.cursor = "pointer"))
      m.on("mouseleave", "point", () => (m.getCanvas().style.cursor = ""))

      // Right-click (desktop) / long-press (touch) an empty spot to file a
      // report pinned exactly there.
      m.on("contextmenu", (e) => cb.current.onReportAt?.(e.lngLat.lat, e.lngLat.lng))
      let lpTimer: number | undefined
      let lpStart: { x: number; y: number } | null = null
      const canvas = m.getCanvas()
      canvas.addEventListener("touchstart", (ev) => {
        if (ev.touches.length !== 1) return
        const tp = ev.touches[0]
        lpStart = { x: tp.clientX, y: tp.clientY }
        lpTimer = window.setTimeout(() => {
          if (!lpStart) return
          const rect = canvas.getBoundingClientRect()
          const ll = m.unproject([lpStart.x - rect.left, lpStart.y - rect.top])
          cb.current.onReportAt?.(ll.lat, ll.lng)
        }, 550)
      }, { passive: true })
      const cancelLp = (ev?: TouchEvent) => {
        if (ev && lpStart && ev.touches[0]) {
          const dx = ev.touches[0].clientX - lpStart.x
          const dy = ev.touches[0].clientY - lpStart.y
          if (Math.hypot(dx, dy) < 12) return
        }
        window.clearTimeout(lpTimer)
        lpStart = null
      }
      canvas.addEventListener("touchmove", cancelLp, { passive: true })
      canvas.addEventListener("touchend", () => cancelLp(), { passive: true })
    })

    const ro = new ResizeObserver(() => m.resize())
    ro.observe(ref.current)
    const onVis = () => !document.hidden && m.resize()
    document.addEventListener("visibilitychange", onVis)
    return () => {
      ro.disconnect()
      document.removeEventListener("visibilitychange", onVis)
      rings.clear()
      m.remove()
      map.current = null
      setStyleReady(false)
      fitted.current = false
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  // theme change: swap the style, the camera stays where it is
  const shownTheme = useRef(theme)
  useEffect(() => {
    const m = map.current
    if (!m || shownTheme.current === theme) return
    shownTheme.current = theme
    setStyleReady(false)
    m.setStyle(styleFor(theme), { diff: false })
  }, [theme])

  // push data
  useEffect(() => {
    const m = map.current
    if (!m || !styleReady) return
    ;(m.getSource("reports") as maplibregl.GeoJSONSource | undefined)?.setData(pointFC)
    if (!fitted.current && pointFC.features.length > 0) {
      fitted.current = true
      const b = new maplibregl.LngLatBounds()
      for (const f of pointFC.features) b.extend((f.geometry as GeoJSON.Point).coordinates as [number, number])
      // on a wide screen the key sits over the bottom left corner
      const wide = m.getContainer().clientWidth > 700
      m.fitBounds(b, { padding: { top: 60, bottom: 60, right: 70, left: wide ? 400 : 40 }, maxZoom: 6, duration: 600 })
    }
  }, [pointFC, styleReady])

  useEffect(() => {
    const m = map.current
    if (!m || !focus) return
    // easeTo, not flyTo: flyTo arcs out to a wide zoom on long trips. The
    // requested zoom is a floor, so selecting never zooms the map out.
    const calm = matchMedia("(prefers-reduced-motion: reduce)").matches
    m.easeTo({ center: [focus.lon, focus.lat], zoom: Math.max(m.getZoom(), focus.zoom || 6), duration: calm ? 0 : 900 })
  }, [focus])

  useEffect(() => {
    const m = map.current
    if (!m || !styleReady || !m.getLayer("selected")) return
    m.setFilter("selected", ["==", ["get", "id"], selectedId ?? -1])
  }, [selectedId, styleReady])

  return <div ref={ref} className="map" />
}
