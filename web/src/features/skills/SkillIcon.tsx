/** Deterministic colored skill icon: emoji when set, otherwise a colored initial. */

import styles from "./SkillIcon.module.css";

function hueFor(name: string): number {
  let hash = 0;
  for (const char of name) hash = (hash * 31 + char.codePointAt(0)!) >>> 0;
  return (hash * 47) % 360;
}

export function SkillIcon({
  name, emoji, size = 36,
}: {
  name: string;
  emoji?: string;
  size?: number;
}) {
  const text = (emoji || "").trim()
    || Array.from(name.trim())[0]?.toUpperCase()
    || "?";
  const hue = hueFor(name || text);
  return (
    <span
      className={styles.icon}
      style={{
        width: size,
        height: size,
        fontSize: emoji ? Math.round(size * 0.48) : Math.round(size * 0.42),
        background: `color-mix(in srgb, hsl(${hue} 70% 55%) 16%, var(--surface))`,
        color: `hsl(${hue} 58% 40%)`,
      }}
      aria-hidden="true"
    >
      {text}
    </span>
  );
}
