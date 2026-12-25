import { describe, expect, it } from "vitest"
import { kindOf } from "./kinds"

describe("kindOf", () => {
  it("takes the most serious kind of several categories", () => {
    expect(kindOf("assembly,violence")).toBe("attack")
    expect(kindOf("propaganda, arson")).toBe("damage")
  })
  it("does not let who it was aimed at decide what happened", () => {
    expect(kindOf("racism,threat")).toBe("threat")
    expect(kindOf("antisemitism")).toBe("other")
  })
  it("treats unknown and unclassified entries as other", () => {
    expect(kindOf("far_right_mention")).toBe("other")
    expect(kindOf("")).toBe("other")
  })
})
