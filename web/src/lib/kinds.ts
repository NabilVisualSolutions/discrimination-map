import { Ban, CircleDot, Flag, Flame, MessageSquareWarning, UserX, type IconNode } from "lucide"

/**
 * What happened, in five kinds plus "other". The server stores finer
 * categories (backend/lawref.py); several of them say who it was aimed at
 * (racism, antisemitism, ...) and not what happened, so they never decide the
 * kind. Colour is always paired with the kind's symbol.
 */
export const KINDS = ["attack", "threat", "damage", "speech", "march", "other"] as const
export type Kind = (typeof KINDS)[number]

const KIND_OF: Record<string, Kind> = {
  violence: "attack",
  sexual_violence: "attack",
  threat: "threat",
  harassment: "threat",
  arson: "damage",
  incitement: "speech",
  propaganda: "speech",
  banned_symbol: "speech",
  holocaust_denial: "speech",
  assembly: "march",
  banned_org: "march",
}

export const KIND_ICONS: Record<Kind, IconNode> = {
  attack: UserX,
  threat: MessageSquareWarning,
  damage: Flame,
  speech: Ban,
  march: Flag,
  other: CircleDot,
}

/** The CSS colour of a kind (theme.css), for DOM elements. */
export const kindColor = (k: Kind) => `var(--kind-${k})`

/**
 * The kind of an entry. `category` may name several categories; the most
 * serious one wins (order of KINDS), so an assault at a march reads "attack".
 */
export function kindOf(category: string): Kind {
  const kinds = category
    .split(/[,|/]/)
    .map((c) => KIND_OF[c.trim().toLowerCase()])
    .filter(Boolean)
  return KINDS.find((k) => kinds.includes(k)) ?? "other"
}
