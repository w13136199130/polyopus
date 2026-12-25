import { Component, type ErrorInfo, type ReactNode } from "react";
import { useSharedUiT } from "@/lib/sharedUiI18n";
import styles from "./states.module.css";

interface Props {
  children: ReactNode;
}

interface State {
  error: Error | null;
}

function ErrorBoundaryFallback({
  error,
  onRetry,
}: {
  error: Error;
  onRetry: () => void;
}) {
  const t = useSharedUiT();
  return (
    <div className={styles.stateBox} role="alert">
      <p className={`${styles.stateTitle} ${styles.stateTitleDanger}`}>{t("页面出错了")}</p>
      <p className={styles.stateHint}>{String(error.message)}</p>
      {error.stack ? (
        <p className={styles.traceId}>
          <code>{error.stack.split("\n")[1]?.trim()}</code>
        </p>
      ) : null}
      <button
        type="button"
        className={styles.stateAction}
        onClick={onRetry}
      >
        {t("重试")}
      </button>
    </div>
  );
}

/**
 * Wrap-level boundary (mount under routes or feature roots). Radix handles
 * overlay focus; this one catches render crashes and offers a retry that
 * remounts the subtree.
 */
export class ErrorBoundary extends Component<Props, State> {
  state: State = { error: null };

  static getDerivedStateFromError(error: Error): State {
    return { error };
  }

  componentDidCatch(error: Error, info: ErrorInfo): void {
    console.error("[ErrorBoundary]", error, info.componentStack);
  }

  render(): ReactNode {
    if (this.state.error) {
      return (
        <ErrorBoundaryFallback
          error={this.state.error}
          onRetry={() => this.setState({ error: null })}
        />
      );
    }
    return this.props.children;
  }
}
