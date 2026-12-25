import { useState } from "react"
import { useTranslation } from "react-i18next"
import { KINDS } from "../../lib/kinds"
import { CERTAINTIES } from "../../lib/certainty"
import { Mark } from "../../lib/Mark"

/** Key to the marks: colour and symbol say what happened, the fill how sure we are. */
export function Legend() {
  const { t } = useTranslation()
  const [open, setOpen] = useState(() => matchMedia("(min-width: 900px) and (min-height: 700px)").matches)
  return (
    <div className={`legend${open ? " open" : ""}`}>
      <button type="button" className="legend-t" aria-expanded={open} onClick={() => setOpen((v) => !v)}>{t("legend.title")}</button>
      {open && (
        <div className="legend-body">
          <h3>{t("legend.kind")}</h3>
          <ul className="legend-kinds">
            {KINDS.map((k) => (
              <li key={k}><Mark kind={k} size={22} />{t(`kind.${k}`)}</li>
            ))}
          </ul>
          <h3>{t("legend.cert")}</h3>
          <ul>
            {CERTAINTIES.map((c) => (
              <li key={c}>
                <Mark kind="other" certainty={c} size={22} />
                <span><b>{t(`cert.${c}`)}.</b> {t(`cert.${c}Hint`)}</span>
              </li>
            ))}
          </ul>
        </div>
      )}
    </div>
  )
}
