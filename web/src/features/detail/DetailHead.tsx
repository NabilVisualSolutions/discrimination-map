import { useTranslation } from "react-i18next"
import { UI_ICONS } from "../../lib/category-icons"
import { LucideIcon } from "../../lib/LucideIcon"

export function DetailHead({ onBack }: { onBack: () => void }) {
  const { t } = useTranslation()
  return (
    <div className="d-head">
      <button className="back" onClick={onBack}>{t("detail.back")}</button>
      <button className="d-close" onClick={onBack} aria-label={t("detail.close")} title={t("detail.close")}>
        <LucideIcon node={UI_ICONS.X} />
      </button>
    </div>
  )
}
