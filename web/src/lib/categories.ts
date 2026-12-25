import { useMemo } from "react"
import { useQuery } from "@tanstack/react-query"
import { useTranslation } from "react-i18next"
import { api, type CategoryMeta } from "./api"

/** Categories with their names in the visitor's language. The server only knows the English ones. */
export function useCategories(): Record<string, CategoryMeta> {
  const { t, i18n } = useTranslation()
  const { data } = useQuery({ queryKey: ["categories"], queryFn: api.categories, staleTime: 3_600_000 })
  return useMemo(
    () => Object.fromEntries(Object.entries(data ?? {}).map(([k, c]) => [k, { ...c, label: t(`cat.${k}`, { defaultValue: c.label }) }])),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [data, i18n.language]
  )
}
