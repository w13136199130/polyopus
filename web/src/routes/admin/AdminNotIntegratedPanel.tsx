/** Honest empty state for tabs whose backend is not implemented yet. */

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
  return (
    <section className={styles.panel} data-testid="admin-not-integrated">
      <div className={styles.notIntegrated}>
        <span className={styles.notIntegratedBadge}>尚未接入</span>
        <h2>{title}</h2>
        <p>{description}</p>
        <ul>
          {points.map((point) => <li key={point}>{point}</li>)}
        </ul>
        <p className={styles.muted}>
          当前账号仍可使用密码登录；接入后会在此页配置，不会影响已有账号。
        </p>
      </div>
    </section>
  );
}
