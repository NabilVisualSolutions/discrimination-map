import { describe, expect, it } from "vitest"
import de from "../locales/de.json"
import en from "../locales/en.json"
import fr from "../locales/fr.json"
import ar from "../locales/ar.json"
import { NO_FILTERS, binAxis, binFor, binStart, fromParams, niceMax, sumBins, toParams } from "./incidents"

describe("time bins", () => {
  it("starts weeks on Monday and keeps empty bins", () => {
    expect(binStart("2026-12-27", "week")).toBe("2026-12-21")
    expect(binStart("2026-12-21", "week")).toBe("2026-12-21")
    expect(binAxis(["2026-11-30", "2026-12-20"], "week")).toEqual(["2026-11-30", "2026-12-07", "2026-12-14"])
    expect(binAxis(["2025-11-05", "2026-02-01"], "month")).toEqual(["2025-11-01", "2025-12-01", "2026-01-01", "2026-02-01"])
  })
  it("loses no incident when binning", () => {
    expect(sumBins({ "2026-12-01": 2, "2026-12-31": 3, "2027-01-01": 1 }, "month")).toEqual({ "2026-12-01": 5, "2027-01-01": 1 })
  })
  it("picks a bin by the length of the period", () => {
    expect(binFor(["2026-12-01", "2026-12-25"])).toBe("day")
    expect(binFor(["2026-07-01", "2026-12-25"])).toBe("week")
    expect(binFor(["2020-07-01", "2026-12-25"])).toBe("month")
  })
  it("rounds the axis up", () => {
    expect([0, 4, 7, 37, 101, 940].map(niceMax)).toEqual([4, 4, 8, 40, 150, 1000])
  })
})

describe("filters in the address", () => {
  it("round-trips, and drops what the server would refuse", () => {
    const f = { ...NO_FILTERS, q: "Halle", country: "DE", review: "sources" as const, date_from: "2026-12-01" }
    expect(fromParams(toParams(f))).toEqual(f)
    expect(toParams(NO_FILTERS).toString()).toBe("")
    expect(fromParams(new URLSearchParams("review=x&country=Germany&date_to=soon"))).toEqual(NO_FILTERS)
  })
})

it("every language has every text, with the same placeholders", () => {
  const holes = (s: string) => (s.match(/\{+\w+\}+/g) ?? []).sort()
  for (const l of [de, fr, ar] as Record<string, string>[]) {
    expect(Object.keys(l).sort()).toEqual(Object.keys(en).sort())
    for (const [k, v] of Object.entries(en)) expect(holes(l[k]), k).toEqual(holes(v))
  }
  // i18next only fills {{double}} braces; a single brace shows up as text
  for (const l of [en, de, fr, ar]) for (const [k, v] of Object.entries(l)) expect(v.replace(/\{\{\w+\}\}/g, ""), k).not.toMatch(/\{\w+\}/)
})
