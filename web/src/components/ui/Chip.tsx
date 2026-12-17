import type { ReactNode } from "react";
import styles from "./Chip.module.css";

export interface ChipProps {
  children: ReactNode;
  active?: boolean;
  /** Count shown after the label, e.g. 全部 12. */
  count?: number;
  /** `alert` renders the count as a highlighted unread badge. */
  countTone?: "muted" | "alert";
  onClick?: () => void;
  disabled?: boolean;
  testId?: string;
  /** Native tooltip, e.g. why a chip is disabled. */
  title?: string;
  /** Optional layout hook for the caller (e.g. truncating long labels). */
  className?: string;
}

/** Pill filter/segment. Uses a button when interactive, otherwise a span. */
export function Chip({
  children,
  active,
  count,
  countTone = "muted",
  onClick,
  disabled,
  testId,
  title,
  className,
}: ChipProps) {
  const content = (
    <>
      <span>{children}</span>
      {typeof count === "number" ? (
        <em className={`${styles.count} ${countTone === "alert" ? styles.countAlert : ""}`}>
          {count}
        </em>
      ) : null}
    </>
  );
  const classes = [styles.chip, active ? styles.active : "", className ?? ""]
    .filter(Boolean)
    .join(" ");
  if (!onClick) {
    return (
      <span
        className={classes}
        data-testid={testId}
        title={title}
      >
        {content}
      </span>
    );
  }
  return (
    <button
      type="button"
      className={classes}
      aria-pressed={Boolean(active)}
      disabled={disabled}
      data-testid={testId}
      title={title}
      onClick={onClick}
    >
      {content}
    </button>
  );
}
