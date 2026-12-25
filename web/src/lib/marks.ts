import { KIND_ICONS, kindColor, type Kind } from "./kinds"
import type { Certainty } from "./certainty"

/** Colours for one mark. CSS values: var() in the page, resolved hex on the map. */
export type MarkColors = { kind: string; ground: string; ink: string; kindInk: string }

export const cssColors = (kind: Kind): MarkColors => ({
  kind: kindColor(kind),
  ground: "var(--paper)",
  ink: "var(--ink)",
  kindInk: "var(--kind-ink)",
})

/** The round mark of an entry: colour and symbol say what happened, the fill how sure we are. */
export function markSvg(kind: Kind, certainty: Certainty, c: MarkColors, size: number): string {
  const ring =
    certainty === "checked"
      ? `<circle cx="16" cy="16" r="15" style="fill:${c.kind}"/>`
      : `<circle cx="16" cy="16" r="13.7" style="fill:${c.ground};stroke:${c.kind}" stroke-width="2.6"${certainty === "lead" ? ' stroke-dasharray="4.2 3.2"' : ""}/>`
  const icon = KIND_ICONS[kind]
    .map(([tag, a]) => `<${tag}${Object.entries(a).map(([k, v]) => ` ${k}="${String(v)}"`).join("")}/>`)
    .join("")
  return (
    `<svg xmlns="http://www.w3.org/2000/svg" width="${size}" height="${size}" viewBox="0 0 32 32" aria-hidden="true">${ring}` +
    `<g transform="translate(7.3 7.3) scale(.725)" style="fill:none;stroke:${certainty === "checked" ? c.kindInk : c.ink}" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round">${icon}</g></svg>`
  )
}
