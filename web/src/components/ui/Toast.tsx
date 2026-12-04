import { useEffect, useRef } from "react";

import styles from "./Toast.module.css";

export type ToastTone = "success" | "error" | "warning" | "info";

export interface ToastProps {
  message: string | null;
  tone?: ToastTone;
  /** Auto-dismiss delay in ms; defaults per tone. */
  duration?: number;
  onClose: () => void;
}

const ICONS: Record<ToastTone, string> = {
  success: "✓",
  error: "×",
  warning: "!",
  info: "i",
};

const DEFAULT_DURATION: Record<ToastTone, number> = {
  success: 3_000,
  info: 4_000,
  warning: 5_000,
  error: 6_000,
};

/** Top-center transient feedback; never occupies layout space. */
export function Toast({
  message,
  tone = "success",
  duration,
  onClose,
}: ToastProps) {
  const closeRef = useRef(onClose);
  closeRef.current = onClose;
  const timeout = duration ?? DEFAULT_DURATION[tone];

  useEffect(() => {
    if (!message) return;
    const timer = window.setTimeout(() => closeRef.current(), timeout);
    return () => window.clearTimeout(timer);
  }, [message, timeout]);

  if (!message) return null;
  return (
    <button
      type="button"
      className={`${styles.toast} ${styles[tone]}`}
      role="status"
      aria-live="polite"
      aria-label={`${message}，点击关闭`}
      data-testid="toast"
      data-tone={tone}
      onClick={() => closeRef.current()}
    >
      <span className={styles.icon} aria-hidden="true">{ICONS[tone]}</span>
      <span className={styles.text}>{message}</span>
    </button>
  );
}
