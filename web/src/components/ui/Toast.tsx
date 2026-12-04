import { useEffect, useRef } from "react";

import styles from "./Toast.module.css";

export type ToastTone = "success" | "error" | "info";

export interface ToastProps {
  message: string | null;
  tone?: ToastTone;
  /** Auto-dismiss delay in ms. */
  duration?: number;
  onClose: () => void;
}

const ICONS: Record<ToastTone, string> = {
  success: "✓",
  error: "!",
  info: "i",
};

/** Top-center transient feedback; never occupies layout space. */
export function Toast({
  message,
  tone = "success",
  duration = 3_500,
  onClose,
}: ToastProps) {
  const closeRef = useRef(onClose);
  closeRef.current = onClose;

  useEffect(() => {
    if (!message) return;
    const timer = window.setTimeout(() => closeRef.current(), duration);
    return () => window.clearTimeout(timer);
  }, [message, duration]);

  if (!message) return null;
  return (
    <button
      type="button"
      className={`${styles.toast} ${styles[tone]}`}
      role="status"
      aria-live="polite"
      aria-label={`${message}，点击关闭`}
      data-testid="toast"
      onClick={() => closeRef.current()}
    >
      <span className={styles.icon} aria-hidden="true">{ICONS[tone]}</span>
      <span className={styles.text}>{message}</span>
    </button>
  );
}
