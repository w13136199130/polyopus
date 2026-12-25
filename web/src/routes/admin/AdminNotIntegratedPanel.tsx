/** Honest empty state for tabs whose backend is not implemented yet. */

import { useAdminUsersT } from "@/lib/adminUsersI18n";
import styles from "./AdminUsers.module.css";

export function AdminNotIntegratedPanel({
  title,
  description,
  points,
}: {
  title: string;
  description: string;
  points: string[];
}) {
  const ct = useAdminUsersT();
  return (
    <section className={styles.panel} data-testid="admin-not-integrated">
      <div className={styles.notIntegrated}>
        <span className={styles.notIntegratedBadge}>{ct("尚未接入")}</span>
        <h2>{ct(title)}</h2>
        <p>{ct(description)}</p>
        <ul>
          {points.map((point) => <li key={point}>{ct(point)}</li>)}
        </ul>
        <p className={styles.muted}>
          {ct("当前账号仍可使用密码登录；接入后会在此页配置，不会影响已有账号。")}
        </p>
      </div>
    </section>
  );
}
