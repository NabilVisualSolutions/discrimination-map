import type { Kind } from "./kinds"
import type { Certainty } from "./certainty"
import { cssColors, markSvg } from "./marks"

/** Decorative: every place that shows a mark also names the kind in words. */
export function Mark({ kind, certainty = "checked", size = 28 }: { kind: Kind; certainty?: Certainty; size?: number }) {
  // The string is built only from our own icon data and colour variables.
  return <span className="mark" dangerouslySetInnerHTML={{ __html: markSvg(kind, certainty, cssColors(kind), size) }} />
}
