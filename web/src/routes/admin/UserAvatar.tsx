/** Initial/emoji avatar used by the user table, cards and drawers. */

import styles from "./AdminUsers.module.css";

export function UserAvatar({
  name,
  username,
  emoji,
  dataUrl,
  size = 32,
}: {
  name: string;
  username: string;
  emoji?: string | null;
  dataUrl?: string | null;
  size?: number;
}) {
  if (dataUrl) {
    return (
      <img
        className={styles.avatar}
        src={dataUrl}
        alt=""
        style={{ width: size, height: size, objectFit: "cover" }}
      />
    );
  }
  if (emoji) {
    return (
      <span
        className={styles.avatar}
        style={{ width: size, height: size, fontSize: size * 0.55 }}
        aria-hidden="true"
      >
        {emoji}
      </span>
    );
  }
  const initial = (name.trim() || username.trim() || "?").slice(0, 1).toUpperCase();
  const hue = [...username].reduce((sum, ch) => sum + ch.charCodeAt(0), 0) % 360;
  return (
    <span
      className={styles.avatar}
      style={{
        width: size,
        height: size,
        fontSize: size * 0.42,
        background: `hsl(${hue} 55% 90%)`,
        color: `hsl(${hue} 45% 32%)`,
      }}
      aria-hidden="true"
    >
      {initial}
    </span>
  );
}
