/**
 * Chat column status banners: stream reconnecting indicator, read-only
 * notices, scroll-to-bottom pill and model availability alerts.
 */

import type { RefObject } from "react";
import { Link } from "react-router";
import { Button, StreamConnectingIndicator } from "@/components/ui";
import type { StreamError, TurnStatus } from "@/features/chat/streamStore";
import styles from "./ChatPage.module.css";

interface ChatColumnTopNoticesProps {
  reconnecting: boolean;
  threadReadOnly: boolean;
  canWrite: boolean;
  streamStatus?: TurnStatus;
  streamError?: StreamError | null;
  onRetryStream?: () => void;
}

export function ChatColumnTopNotices({
  reconnecting,
  threadReadOnly,
  canWrite,
  streamStatus,
  streamError,
  onRetryStream,
}: ChatColumnTopNoticesProps) {
  return (
    <>
      {streamError ? (
        <div
          role="alert"
          className={`${styles.modelAlert} ${styles.streamError}`}
          data-testid="stream-error"
        >
          <span>
            <b>{streamStatus === "failed" ? "本轮生成失败" : "生成中断"}</b>
            <span>
              {streamError.message}
              {streamError.code ? `（${streamError.code}）` : ""}
            </span>
          </span>
          {streamError.retryable && onRetryStream ? (
            <Button
              size="sm"
              variant="outline"
              data-testid="stream-error-retry"
              onClick={onRetryStream}
            >
              重试
            </Button>
          ) : null}
        </div>
      ) : null}
      {reconnecting ? (
        <div className={styles.connecting}><StreamConnectingIndicator /></div>
      ) : null}
      {threadReadOnly ? (
        <div
          role="banner"
          className={styles.readonly}
          data-testid="thread-readonly-banner"
        >
          共享会话（只读）：可以查看消息，仅创建者可继续发送、修改或删除。
        </div>
      ) : !canWrite ? (
        <div role="banner" className={styles.readonly}>
          只读角色：可以查看会话与数据，不能发送消息或修改配置。
        </div>
      ) : null}
    </>
  );
}

interface ChatColumnBottomNoticesProps {
  threadId: string | null;
  showScroll: boolean;
  scrollRef: RefObject<HTMLDivElement | null>;
  onHideScrollHint: () => void;
  simulated: boolean;
  modelUnavailable: boolean;
  missingProvider: boolean;
}

export function ChatColumnBottomNotices({
  threadId,
  showScroll,
  scrollRef,
  onHideScrollHint,
  simulated,
  modelUnavailable,
  missingProvider,
}: ChatColumnBottomNoticesProps) {
  return (
    <>
      {threadId && showScroll ? (
        <button
          type="button"
          aria-label="回到底部"
          data-testid="scroll-bottom"
          className={styles.scrollBtn}
          onClick={() => {
            const node = scrollRef.current;
            if (node) {
              node.scrollTop = node.scrollHeight;
              onHideScrollHint();
            }
          }}
        >
          ↓
        </button>
      ) : null}

      {simulated ? (
        <div className={styles.modelAlert} role="status" data-testid="model-simulated">
          <span>
            <b>模拟输出（FakeModel）</b>
            <span>当前未接入真实模型，仅用于开发/测试；回复不会调用任何外部模型。</span>
          </span>
          <Link to="/admin?tab=models">配置模型</Link>
        </div>
      ) : null}

      {modelUnavailable ? (
        <div className={styles.modelAlert} role="alert" data-testid="model-missing">
          <span>
            <b>尚未配置可用模型</b>
            <span>
              {missingProvider
                ? "请先在管理端配置 provider 或设置环境变量；当前无法调用模型。"
                : "环境变量缺少 API Key；当前无法发送消息。"}
            </span>
          </span>
          <Link to="/admin?tab=models">配置模型</Link>
        </div>
      ) : null}
    </>
  );
}
