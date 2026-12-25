import { PageShell } from "@/layouts/PageShell";
import { t, useLocale } from "@/lib/i18n";
import { capabilityText } from "@/lib/capabilityI18n";
import styles from "./ComingSoonPage.module.css";

interface Props {
  title: string;
  milestone: string;
  note?: string;
}

/** Placeholder for pages outside v0.5 — the sidebar must not lie (docs/48 F2). */
export function ComingSoonPage({ title, milestone, note }: Props) {
  const locale = useLocale();
  return (
    <PageShell title={capabilityText(title, locale)}>
      <div className={styles.box}>
        <span className={styles.badge}>{milestone}</span>
        <p className={styles.text}>
          {note ? capabilityText(note, locale) : t("page.soon.default", locale)}
        </p>
      </div>
    </PageShell>
  );
}
