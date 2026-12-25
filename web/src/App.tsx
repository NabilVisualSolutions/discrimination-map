import { useEffect, useMemo, useState } from "react"
import { useQuery } from "@tanstack/react-query"
import { useTranslation } from "react-i18next"
import { api, type Law, type Report, type ReportStatus } from "./lib/api"
import { MapView } from "./features/map/MapView"
import { MapBoundary } from "./features/map/MapBoundary"
import { ReportModal } from "./features/report/ReportModal"
import { ConsentBanner } from "./ConsentBanner"
import { latestEditable, minutesLeft, type MineEntry } from "./lib/mine"
import { useCategories } from "./lib/categories"
import { hasWebGL } from "./lib/webgl"
import { useTheme } from "./lib/theme"
import { kindOf } from "./lib/kinds"
import { certaintyOf } from "./lib/certainty"
import { toEntry, type MapEntry } from "./lib/incidents"
import { IncidentFile } from "./features/incidents/IncidentFile"
import { useReadyDrafts } from "./features/incidents/VolunteerReview"
import { Header, Icon, Nav, type Tab } from "./features/shell/Header"
import { FilterPanel, NO_FILTER, PERIOD_DAYS, PeriodChips, filterCount, type Filter, type Period } from "./features/shell/Filters"
import { Legend } from "./features/shell/Legend"
import { EntryList } from "./features/list/EntryList"
import { IncidentTable } from "./features/list/IncidentTable"
import { Learn } from "./features/learn/Learn"
import { HelpOut } from "./features/help/HelpOut"
import { ReviewQueue } from "./features/review/ReviewQueue"
import { DetailHead } from "./features/detail/DetailHead"
import { ReportDetail } from "./features/detail/ReportDetail"

// A wide screen shows a side panel next to the map. A phone shows one of the
// two, with the sections at the bottom and the Report button above them.

const DAY = 86400
const when = (r: Report) => r.occurred_at ?? r.created_at

const flag = (key: string) => {
  try {
    return sessionStorage.getItem(key) === "1"
  } catch {
    return false
  }
}
const setFlag = (key: string) => {
  try {
    sessionStorage.setItem(key, "1")
  } catch {
    /* private mode: dismissed for this page view only */
  }
}

export function App() {
  const { t, i18n } = useTranslation()
  const [theme, flipTheme] = useTheme()
  const [tab, setTab] = useState<Tab>("map")
  const [selected, setSelected] = useState<Report | MapEntry | null>(null)
  const [reviewing, setReviewing] = useState(false)
  const [asTable, setAsTable] = useState(false)
  const [filter, setFilter] = useState<Filter>(NO_FILTER)
  const [filtersOpen, setFiltersOpen] = useState(false)
  const [period, setPeriod] = useState<Period>("all")
  const [lawFilter, setLawFilter] = useState<string | null>(null)
  const [q, setQ] = useState("")
  const [geoHits, setGeoHits] = useState<{ lat: number; lon: number; label: string }[]>([])
  const [focus, setFocus] = useState<{ lon: number; lat: number; zoom: number } | null>(null)
  const [here, setHere] = useState<Set<number> | null>(null)
  const [context, setContext] = useState(false)
  const [welcome, setWelcome] = useState(() => !flag("dx.notice"))
  const [showReport, setShowReport] = useState(false)
  const [reportPreset, setReportPreset] = useState<{ lat: number; lon: number } | null>(null)
  const [reportCat, setReportCat] = useState<string | null>(null)
  const [reportEdit, setReportEdit] = useState<{ id: number; token: string } | null>(null)
  const [mine, setMine] = useState<MineEntry | null>(() => latestEditable())

  // One pin per incident: every checked one plus the newest leads. The rest is
  // on /incidents, so the map never has to load everything.
  const mapQ = useQuery({ queryKey: ["incident-map", context], queryFn: () => api.incidentMap(context), staleTime: 60_000, refetchInterval: 60_000, placeholderData: (p) => p })
  const lawsQ = useQuery({ queryKey: ["laws", i18n.language], queryFn: () => api.laws(i18n.language), staleTime: 600_000 })
  const meQ = useQuery({ queryKey: ["me"], queryFn: api.me, staleTime: 300_000, retry: false })
  const me = meQ.data ?? null
  const isReviewer = me?.role === "ADMIN" || me?.role === "VERIFIER"

  const queueQ = useQuery({
    queryKey: ["review-queue"],
    queryFn: () => api.adminReports({ status: "unverified", limit: 200 }),
    enabled: isReviewer,
    staleTime: 30_000,
  })
  // What people filed waits for a person, so it is asked for every minute.
  const filedQ = useQuery({
    queryKey: ["filed-queue"],
    queryFn: () => api.adminReports({ status: "pending", limit: 200 }),
    enabled: isReviewer,
    staleTime: 30_000,
    refetchInterval: 60_000,
  })
  const readyQ = useReadyDrafts(isReviewer)
  const waiting = (readyQ.data?.length ?? 0) + (filedQ.data?.total ?? 0)

  const reports = useMemo(() => (mapQ.data?.incidents ?? []).map(toEntry), [mapQ.data])
  const categories = useCategories()
  const laws: Law[] = lawsQ.data?.laws ?? []

  // What the map draws: every filter except the search box, so the map stays
  // legible while you type.
  const onMap = useMemo(() => {
    const days = PERIOD_DAYS[period]
    const from = days ? Date.now() / 1000 - days * DAY : 0
    const cats = (r: Report) => r.category.split(/[,|/]/).map((s) => s.trim().toLowerCase())
    return reports.filter(
      (r) =>
        when(r) >= from &&
        !filter.kinds.has(kindOf(r.category)) &&
        (filter.aimed.size === 0 || cats(r).some((c) => filter.aimed.has(c))) &&
        (!filter.checkedOnly || certaintyOf(r) === "checked") &&
        (!lawFilter || r.law === lawFilter)
    )
  }, [reports, period, filter, lawFilter])

  const listed = useMemo(() => {
    const needle = q.trim().toLowerCase()
    return onMap
      .filter((r) => !here || here.has(r.id))
      .filter(
        (r) =>
          !needle ||
          [r.title, r.place ?? "", categories[r.category.split(",")[0]]?.label ?? r.category].join(" ").toLowerCase().includes(needle) ||
          String(r.id) === needle
      )
      .sort((a, b) => when(b) - when(a))
  }, [onMap, here, q, categories])

  const moderate = async (r: Report, status: ReportStatus) => {
    await api.setStatus(r.id, status)
    await Promise.all([mapQ.refetch(), queueQ.refetch(), filedQ.refetch()])
    setSelected((s) => (s && !("incident" in s) && s.id === r.id ? { ...s, status } : s))
  }
  // The original words are gone after a rewrite, so the open copy goes too.
  const afterRewrite = async () => {
    await Promise.all([mapQ.refetch(), queueQ.refetch(), filedQ.refetch()])
    setSelected(null)
    setTab("help")
    setReviewing(true)
  }
  const openDetail = (r: Report | MapEntry) => {
    setSelected(r)
    // zoom is a floor (see MapView): selecting centres on the incident and never zooms out
    if (r.lat != null && r.lon != null) setFocus({ lat: r.lat, lon: r.lon, zoom: 9 })
  }
  const closeDetail = () => setSelected(null)
  const showOnMap = (lat: number, lon: number) => {
    setFocus({ lat, lon, zoom: 12 })
    setTab("map")
    if (!matchMedia("(min-width: 900px)").matches) setSelected(null)
  }
  const hideIncident = async (id: number) => {
    await api.hideIncident(id)
    await mapQ.refetch()
    closeDetail()
  }
  const openMany = (ids: number[]) => {
    setHere(new Set(ids))
    setSelected(null)
    setAsTable(false)
    setTab("list")
  }
  const goTab = (v: Tab) => {
    setTab(v)
    setSelected(null)
    setReviewing(false)
    if (v !== "list") setHere(null)
  }
  const report = (preset: { lat: number; lon: number } | null = null, category: string | null = null) => {
    setReportEdit(null)
    setReportPreset(preset)
    setReportCat(category)
    setShowReport(true)
  }

  // A new view starts at its top, not where the list was scrolled to.
  useEffect(() => {
    document.querySelector(".panel")?.scrollTo(0, 0)
  }, [selected?.id, tab, here, reviewing])

  useEffect(() => {
    if (!selected) return
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape" && !showReport) closeDetail()
    }
    document.addEventListener("keydown", onKey)
    return () => document.removeEventListener("keydown", onKey)
  }, [selected, showReport])

  // Deep link from the "edit link" handed back at submission time. The link
  // keeps the token in the URL FRAGMENT (#report=..&token=..): a fragment is
  // never sent to the server, so it stays out of Cloudflare, Caddy and uvicorn
  // access logs. Links issued before 2026-10-20 used the query string; those
  // still open, and the token is removed from the address bar at once.
  useEffect(() => {
    const fromHash = new URLSearchParams(location.hash.replace(/^#/, ""))
    const fromQuery = new URLSearchParams(location.search)
    const p = fromHash.get("token") ? fromHash : fromQuery
    const id = Number(p.get("report"))
    const token = p.get("token")
    if (id && token) {
      setReportEdit({ id, token })
      setShowReport(true)
      history.replaceState(null, "", location.pathname)
    }
    // The mailbox check lands on /?verified=1|0 and is answered under Help out.
    if (fromQuery.has("verified")) setTab("help")
  }, [])

  useEffect(() => {
    if (q.trim().length < 3) {
      setGeoHits([])
      return
    }
    let live = true
    const id = setTimeout(async () => {
      try {
        const hits = (await api.geocode(q.trim())).slice(0, 5)
        if (live) setGeoHits(hits)
      } catch {
        if (live) setGeoHits([])
      }
    }, 450)
    return () => {
      live = false
      clearTimeout(id)
    }
  }, [q])

  // Going to a place moves the map and empties the box: keeping the place's
  // long name there would filter the list down to nothing.
  const goPlace = (h: { lat: number; lon: number }) => {
    setFocus({ lat: h.lat, lon: h.lon, zoom: 10 })
    setQ("")
    setGeoHits([])
    goTab("map")
  }

  const nFilters = filterCount(filter)
  const unavailable = <div className="map-fallback" role="note"><p>{t("map.unavailable")}</p></div>

  const search = (
    <div className="search">
      <div className="search-row">
        <input type="search" value={q} onChange={(e) => setQ(e.target.value)} placeholder={t("search.ph")} aria-label={t("search.ph")} />
        <button type="button" className="btn" aria-expanded={filtersOpen} onClick={() => setFiltersOpen((v) => !v)}>
          {nFilters ? t("filter.buttonN", { n: nFilters }) : t("filter.button")}
        </button>
      </div>
      {geoHits.length > 0 && (
        <div className="geo">
          {geoHits.map((h) => (
            <button key={h.label + h.lat} type="button" onClick={() => goPlace(h)}>
              <Icon d="M12 21s7-6.2 7-11.500a7 7 0 10-14 0C5 14.800 12 21 12 21zM12 12a2.500 2.500 0 100-5 2.500 2.500 0 000 5z" />
              <span>{t("search.goTo", { place: h.label })}</span>
            </button>
          ))}
        </div>
      )}
      {filtersOpen && <FilterPanel filter={filter} onChange={setFilter} categories={categories} context={context} onContext={setContext} />}
      <PeriodChips period={period} onChange={setPeriod} />
      {lawFilter && (
        <button type="button" className="chip" aria-pressed onClick={() => setLawFilter(null)}>
          {t("laws.filtered", { code: lawFilter })} ✕
        </button>
      )}
    </div>
  )

  const list = (
    <>
      {search}
      {welcome && (
        <div className="welcome">
          <h1>{t("welcome.title")}</h1>
          <p>{t("notice")}</p>
          <button
            type="button"
            className="linklike"
            onClick={() => {
              setWelcome(false)
              setFlag("dx.notice")
            }}
          >
            {t("welcome.close")}
          </button>
        </div>
      )}
      {here ? (
        <p className="map-note">
          <b>{t("map.here", { n: here.size })}</b>{" "}
          <button type="button" className="linklike" onClick={() => setHere(null)}>{t("map.hereClear")}</button>
        </p>
      ) : (
        mapQ.data && (
          <p className="map-note">
            {t("map.shown", { shown: listed.length.toLocaleString(i18n.language), total: mapQ.data.total.toLocaleString(i18n.language) })}{" "}
            <a href="/incidents">{t("map.all")}</a>
          </p>
        )
      )}
      <button type="button" className="linklike view-switch" onClick={() => setAsTable((v) => !v)}>
        {t(asTable ? "list.asList" : "list.asTable")}
      </button>
      {mapQ.isLoading && <p className="muted">{t("loadingMap")}</p>}
      {mapQ.isError && !mapQ.data && (
        <p className="muted">{t("ip.error")} <button type="button" className="linklike" onClick={() => mapQ.refetch()}>{t("ip.retry")}</button></p>
      )}
      {mapQ.data && listed.length === 0 && <p className="muted">{t(reports.length === 0 ? "emptyMap" : "noResults")}</p>}
      {asTable ? <IncidentTable rows={listed} onOpen={openDetail} /> : <EntryList rows={listed} categories={categories} onOpen={openDetail} />}
    </>
  )

  const content = selected ? (
    "incident" in selected ? (
      <div className="detail">
        <DetailHead onBack={closeDetail} />
        <IncidentFile
          key={selected.id}
          id={selected.id}
          pin={selected.incident}
          categories={categories}
          actions={(x) => (
            <>
              <div className="d-actions">
                {x.lat != null && <button type="button" className="btn" onClick={() => showOnMap(x.lat!, x.lon!)}>{t("detail.showOnMap")}</button>}
                <a className="btn primary" href={`/incidents/${x.id}`}>{t("inc.openPage")}</a>
              </div>
              {isReviewer && (
                <div className="d-mod">
                  <div className="d-h">{t("mod.title")}</div>
                  <button type="button" className="btn no" onClick={() => hideIncident(x.id)}>{t("mod.hideIncident")}</button>
                </div>
              )}
            </>
          )}
        />
      </div>
    ) : (
      <ReportDetail
        r={selected}
        categories={categories}
        canModerate={isReviewer}
        onModerate={moderate}
        onRewritten={afterRewrite}
        onBack={closeDetail}
        onLocate={(r) => showOnMap(r.lat!, r.lon!)}
      />
    )
  ) : tab === "learn" ? (
    <Learn
      laws={laws}
      lawFilter={lawFilter}
      onLaw={(code) => {
        setLawFilter((f) => (f === code ? null : code))
        goTab("list")
      }}
      onSpot={() => report(null, "banned_symbol")}
    />
  ) : tab === "help" ? (
    reviewing && isReviewer ? (
      <div className="page">
        <button type="button" className="linklike back" onClick={() => setReviewing(false)}>{t("back")}</button>
        <ReviewQueue
          categories={categories}
          filed={filedQ.data?.reports ?? []}
          filedTotal={filedQ.data?.total}
          queue={queueQ.data?.reports ?? []}
          waiting={waiting}
          loading={queueQ.isLoading || filedQ.isLoading}
          onOpen={openDetail}
          onModerate={moderate}
          onDecided={() => void mapQ.refetch()}
        />
      </div>
    ) : (
      <div className="page">
        <HelpOut
          me={me}
          onChanged={async () => {
            await meQ.refetch()
            await queueQ.refetch()
          }}
          onGoReview={() => setReviewing(true)}
          onReport={() => report()}
        />
      </div>
    )
  ) : (
    list
  )

  return (
    <div className={`app tab-${tab}${selected ? " has-detail" : ""}`}>
      <ConsentBanner />
      <Header tab={tab} onTab={goTab} theme={theme} onTheme={flipTheme} onReport={() => report()} badge={waiting} />
      <aside className="panel">{content}</aside>
      <main className="stage">
        {!hasWebGL() ? (
          unavailable
        ) : (
          <MapBoundary fallback={unavailable}>
            <MapView
              reports={onMap}
              onSelect={openDetail}
              onSelectMany={openMany}
              onReportAt={(lat, lon) => report({ lat, lon })}
              focus={focus}
              selectedId={selected && "incident" in selected ? selected.id : null}
              theme={theme}
            />
          </MapBoundary>
        )}
        <Legend />
        <div className="map-search">{tab === "map" && !selected ? search : null}</div>
      </main>
      <div className="floating">
        {mine && (
          <button
            type="button"
            className="btn"
            onClick={() => {
              setReportEdit({ id: mine.id, token: mine.token })
              setReportPreset(null)
              setShowReport(true)
            }}
          >
            {t("editMine", { n: minutesLeft(mine) })}
          </button>
        )}
        <button type="button" className="btn-report phone-report" onClick={() => report()}>{t("report.button")}</button>
      </div>
      <Nav tab={tab} onTab={goTab} className="nav-bottom" badge={waiting} />

      {showReport && (
        <ReportModal
          categories={categories}
          editId={reportEdit?.id}
          editToken={reportEdit?.token}
          presetLat={reportPreset?.lat}
          presetLon={reportPreset?.lon}
          presetCategory={reportCat ?? undefined}
          onClose={() => {
            setShowReport(false)
            setReportEdit(null)
            setReportPreset(null)
            setReportCat(null)
          }}
          onSaved={() => {
            setMine(latestEditable())
            void mapQ.refetch()
          }}
        />
      )}
    </div>
  )
}
