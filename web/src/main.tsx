import { StrictMode, Suspense, lazy } from "react"
import { createRoot } from "react-dom/client"
import { QueryClient, QueryClientProvider } from "@tanstack/react-query"
import "./i18n"
import "@fontsource/clear-sans/400.css"
import "@fontsource/clear-sans/500.css"
import "@fontsource/clear-sans/700.css"
import "./theme.css"
import "./ui.css"
import "./features/incidents/incidents.css"
import { initAnalyticsIfConsented } from "./lib/analytics"
import { applyTheme } from "./lib/theme"

applyTheme()
initAnalyticsIfConsented()

// Two pages, two downloads: the all-incidents page never loads the map code.
const Page = /^\/incidents(\/|$)/.test(location.pathname)
  ? lazy(() => import("./features/incidents/IncidentsPage").then((m) => ({ default: m.IncidentsPage })))
  : lazy(() => import("./App").then((m) => ({ default: m.App })))

const qc = new QueryClient({
  defaultOptions: { queries: { retry: 1, refetchOnWindowFocus: false } },
})

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <QueryClientProvider client={qc}>
      <Suspense fallback={null}>
        <Page />
      </Suspense>
    </QueryClientProvider>
  </StrictMode>
)
