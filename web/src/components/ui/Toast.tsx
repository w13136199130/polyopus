import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";

import { useSharedUiT } from "@/lib/sharedUiI18n";
import styles from "./Toast.module.css";

export type ToastTone = "success" | "error" | "warning" | "info";

export interface ToastProps {
  message: string | null;
  /** Optional heading; defaults to the tone's standard title. */
  title?: string;
  tone?: ToastTone;
  /** Auto-dismiss delay in ms; defaults per tone. */
  duration?: number;
  onClose: () => void;
}

const TITLES: Record<ToastTone, string> = {
  success: "操作成功",
  error: "操作失败",
  warning: "需要注意",
  info: "提示",
};

const DEFAULT_DURATION: Record<ToastTone, number> = {
  success: 3_000,
  info: 4_000,
  warning: 5_000,
  error: 6_000,
};

function ToneIcon({ tone }: { tone: ToastTone }) {
  if (tone === "success") {
    return (
      <svg viewBox="0 0 24 24" aria-hidden="true">
        <circle cx="12" cy="12" r="9" />
        <path d="m8 12.5 2.6 2.6L16.2 9.4" />
      </svg>
    );
  }
  if (tone === "error") {
    return (
      <svg viewBox="0 0 24 24" aria-hidden="true">
        <circle cx="12" cy="12" r="9" />
        <path d="m9 9 6 6m0-6-6 6" />
      </svg>
    );
  }
  if (tone === "warning") {
    return (
      <svg viewBox="0 0 24 24" aria-hidden="true">
        <path d="M12 3.7 21.2 19.4H2.8L12 3.7Z" />
        <path d="M12 9.2v4.6m0 2.8v.2" />
      </svg>
    );
  }
  return (
    <svg viewBox="0 0 24 24" aria-hidden="true">
      <circle cx="12" cy="12" r="9" />
      <path d="M12 10.5v5.2m0-8.2v.2" />
    </svg>
  );
}

/** Top-center transient feedback; never occupies layout space. */
export function Toast({
  message,
  title,
  tone = "success",
  duration,
  onClose,
}: ToastProps) {
  const t = useSharedUiT();
  const closeRef = useRef(onClose);
  closeRef.current = onClose;
  const timeout = duration ?? DEFAULT_DURATION[tone];

  useEffect(() => {
    if (!message) return;
    const timer = window.setTimeout(() => closeRef.current(), timeout);
    return () => window.clearTimeout(timer);
  }, [message, timeout]);

  if (!message) return null;
  const heading = title ?? t(TITLES[tone]);
  return (
    <div
      className={`${styles.toast} ${styles[tone]}`}
      role={tone === "error" ? "alert" : "status"}
      aria-live={tone === "error" ? "assertive" : "polite"}
      aria-label={t("{heading}：{message}，点击关闭", { heading, message })}
      data-testid="toast"
      data-tone={tone}
      onClick={() => closeRef.current()}
    >
      <span className={styles.icon} aria-hidden="true"><ToneIcon tone={tone} /></span>
      <span className={styles.body}>
        <strong className={styles.title}>{heading}</strong>
        <span className={styles.message}>{message}</span>
      </span>
      <button
        type="button"
        className={styles.close}
        aria-label={t("关闭提示")}
        onClick={(event) => {
          event.stopPropagation();
          closeRef.current();
        }}
      >
        <svg viewBox="0 0 24 24" aria-hidden="true">
          <path d="m7 7 10 10M17 7 7 17" />
        </svg>
      </button>
    </div>
  );
}


export interface ToastApi {
  show: (message: string, tone?: ToastTone) => void;
  success: (message: string) => void;
  error: (message: string) => void;
  warning: (message: string) => void;
  info: (message: string) => void;
  clear: () => void;
}

const ToastContext = createContext<ToastApi | null>(null);

interface ToastState {
  id: number;
  message: string;
  tone: ToastTone;
}

/** One app-wide transient feedback host so every page uses the same toast. */
export function ToastProvider({ children }: { children: ReactNode }) {
  const [current, setCurrent] = useState<ToastState | null>(null);
  const seq = useRef(0);

  const show = useCallback((message: string, tone: ToastTone = "info") => {
    seq.current += 1;
    setCurrent({ id: seq.current, message, tone });
  }, []);
  const clear = useCallback(() => setCurrent(null), []);
  const api = useMemo<ToastApi>(() => ({
    show,
    success: (message) => show(message, "success"),
    error: (message) => show(message, "error"),
    warning: (message) => show(message, "warning"),
    info: (message) => show(message, "info"),
    clear,
  }), [show, clear]);

  return (
    <ToastContext.Provider value={api}>
      {children}
      <Toast
        key={current?.id ?? "empty"}
        message={current?.message ?? null}
        tone={current?.tone}
        onClose={clear}
      />
    </ToastContext.Provider>
  );
}

export function useToast(): ToastApi {
  const value = useContext(ToastContext);
  if (!value) throw new Error("useToast must be used inside <ToastProvider>");
  return value;
}

/** Drop-in replacement for legacy page-local notice/error state setters. */
export function useToastFeedback() {
  const toast = useToast();
  const setNotice = useCallback((message: string | null) => {
    if (message) toast.success(message);
    else toast.clear();
  }, [toast]);
  const setError = useCallback((message: string | null) => {
    if (message) toast.error(message);
    else toast.clear();
  }, [toast]);
  return { toast, setNotice, setError };
}
