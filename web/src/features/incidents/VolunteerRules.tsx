import { useTranslation } from "react-i18next"

/** What volunteers may publish. Open where they decide on a list, folded
 *  inside a single report. */
export function VolunteerRules({ open = true }: { open?: boolean }) {
  const { t } = useTranslation()
  return (
    <details className="card rules" open={open}>
      <summary>{t("rules.title")}</summary>
      <h4>{t("rules.namesH")}</h4>
      <ul>
        <li><span aria-hidden="true">✓</span>{t("rules.yes")}</li>
        <li><span aria-hidden="true">✕</span>{t("rules.no")}</li>
        <li><span aria-hidden="true">✕</span>{t("rules.also")}</li>
      </ul>
      <p className="rules-ex">{t("rules.example")}</p>
      <p>{t("rules.links")}</p>
      <p><b>{t("rules.doubt")}</b></p>
      <h4>{t("rules.decideH")}</h4>
      <p>{t("rules.approve")}</p>
      <p>{t("rules.comment")}</p>
      <p>{t("rules.refuse")}</p>
    </details>
  )
}
