import { useSharedUiT } from "@/lib/sharedUiI18n";
import styles from "./states.module.css";

export interface ErrorStateProps {
  title?: string;
  message: string;
  /** Server trace id — shown so users can report it (docs/49 §7.3). */
  traceId?: string;
  onRetry?: () => void;
}

export function ErrorState({ title, message, traceId, onRetry }: ErrorStateProps) {
  const t = useSharedUiT();
  return (
    <div className={styles.stateBox} role="alert">
      <p className={`${styles.stateTitle} ${styles.stateTitleDanger}`}>
        {title ?? t("出错了")}
      </p>
      <p className={styles.stateHint}>{message}</p>
      {traceId ? (
        <p className={styles.traceId}>
          trace: <code>{traceId}</code>
        </p>
      ) : null}
      {onRetry ? (
        <button type="button" className={styles.stateAction} onClick={onRetry}>
          {t("重试")}
        </button>
      ) : null}
    </div>
  );
}
