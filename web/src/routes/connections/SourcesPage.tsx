import { Link } from "react-router";
import { PageShell } from "@/layouts/PageShell";
import { useT } from "@/lib/i18n";
import { useConnectivityT } from "@/lib/connectivityI18n";
import { useCan } from "@/lib/auth/permissions";
import { SourcesTab } from "./SourcesTab";
import styles from "./ChannelsPage.module.css";

/** Webhook 来源管理（从通道页拆出的兼容路由 /sources）. */
export function SourcesPage() {
  const tr = useT();
  const ct = useConnectivityT();
  const canChannels = useCan("channel:read");
  return (
    <PageShell
      title={tr("page.sources.title")}
      subtitle={tr("page.sources.subtitle")}
      actions={canChannels
        ? <Link to="/channels" className={styles.linkBtn}>{ct("返回通道")}</Link>
        : undefined}
    >
      <SourcesTab />
    </PageShell>
  );
}
