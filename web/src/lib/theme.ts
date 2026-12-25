import { useEffect, useState } from "react"

export type Theme = "dark" | "light"

const initial = (): Theme => {
  try {
    const v = localStorage.getItem("dx.theme")
    if (v === "dark" || v === "light") return v
  } catch {
    /* storage blocked: follow the system */
  }
  return matchMedia("(prefers-color-scheme: light)").matches ? "light" : "dark"
}

/** For pages without the switch: apply the visitor's choice before drawing. */
export const applyTheme = () => {
  document.documentElement.dataset.theme = initial()
}

/** Light or dark: the system's setting until the visitor chooses one. */
export function useTheme(): [Theme, () => void] {
  const [theme, setTheme] = useState<Theme>(initial)
  useEffect(() => {
    document.documentElement.dataset.theme = theme
  }, [theme])
  const flip = () =>
    setTheme((v) => {
      const next: Theme = v === "dark" ? "light" : "dark"
      try {
        localStorage.setItem("dx.theme", next)
      } catch {
        /* not persisted */
      }
      return next
    })
  return [theme, flip]
}
