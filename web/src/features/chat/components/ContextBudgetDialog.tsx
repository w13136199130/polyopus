import { useState } from "react";
import { Button, Dialog, ErrorState, Loading } from "@/components/ui";
import { useCompactThread, useThreadContext } from "@/features/chat/api";
import { contextHot, contextPercent } from "@/features/chat/context-usage";
import { chatText, useChatT } from "@/lib/chatI18n";
import { getLocale } from "@/lib/i18n";
import styles from "./ContextBudgetDialog.module.css";

const SEGMENT_LABELS: Record<string, string> = {
  system: "系统提示",
  tools: "工具定义",
  skills: "技能索引",
  memory: "记忆召回",
  knowledge: "知识依据",
  summary: "历史摘要",
  recent: "最近消息",
  input: "输入合计",
  output: "输出预留",
};

function formatTokens(value: number): string {
  if (value >= 1000) return `${(value / 1000).toFixed(1)}k`;
  return String(value);
}

export function ContextBudgetDialog({
  threadId,
  open,
  onOpenChange,
  canWrite,
  onNotice,
  onError,
}: {
  threadId: string | null;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  canWrite: boolean;
  onNotice: (message: string) => void;
  onError: (message: string) => void;
}) {
  const ct = useChatT();
  const query = useThreadContext(threadId, open);
  const compact = useCompactThread();
  const [resultText, setResultText] = useState("");

  const usage = query.data;
  const ratio = contextPercent(usage);
  const hot = contextHot(ratio);

  function runCompact(strategy: "compress" | "clear") {
    if (!threadId) return;
    compact.mutate(
      { threadId, strategy },
      {
        onSuccess: (result) => {
          const text = result.strategy === "none"
            ? ct("当前上下文未超过阈值，无需压缩。")
            : ct(strategy === "clear"
              ? "已清理旧上下文：{before} → {after} tokens"
              : "已压缩上下文：{before} → {after} tokens", {
              before: result.beforeTokens,
              after: result.afterTokens,
            }) + (result.probesPassed ? "" : ct("（摘要探针失败，已使用占位摘要）"));
          setResultText(text);
          if (result.strategy === "none") onError(text);
          else onNotice(text);
        },
        onError: (error) => onError(
          error instanceof Error ? error.message : ct("上下文压缩失败"),
        ),
      },
    );
  }

  return (
    <Dialog
      open={open}
      onOpenChange={onOpenChange}
      title={ct("上下文预算")}
      description={ct("当前会话发往模型的上下文构成与历史压缩")}
      width={520}
      footer={
        <>
          <Button
            size="sm"
            variant="secondary"
            data-testid="chat-context-clear"
            disabled={!canWrite || !threadId || compact.isPending}
            loading={compact.isPending}
            onClick={() => runCompact("clear")}
          >
            {ct("清理旧上下文")}
          </Button>
          <Button
            size="sm"
            data-testid="chat-context-compact"
            disabled={!canWrite || !threadId || compact.isPending}
            loading={compact.isPending}
            onClick={() => runCompact("compress")}
          >
            {ct("压缩上下文")}
          </Button>
        </>
      }
    >
      <div className={styles.root} data-testid="chat-context-dialog">
        {!threadId ? (
          <p className={styles.muted}>{ct("先进入一个会话再查看上下文预算。")}</p>
        ) : query.isLoading ? (
          <Loading label={ct("计算上下文预算…")} />
        ) : query.isError || !usage ? (
          <ErrorState
            message={ct("上下文预算加载失败")}
            onRetry={() => void query.refetch()}
          />
        ) : (
          <>
            <div className={styles.summaryRow}>
              <div>
                <b>{formatTokens(usage.used)}</b>
                <span> / {formatTokens(usage.window)} tokens</span>
              </div>
              <span className={styles.percent}>{ratio}%</span>
            </div>
            <div className={styles.bar} role="progressbar" aria-valuenow={ratio} aria-valuemin={0} aria-valuemax={100}>
              <div
                className={`${styles.barFill} ${hot ? styles.barHot : ""}`}
                style={{ width: `${ratio}%` }}
              />
            </div>
            {usage.compactedAt ? (
              <p className={styles.meta}>
                {ct("上次压缩：{time}", {
                  time: new Date(usage.compactedAt * 1000).toLocaleString(getLocale()),
                })}
                {typeof usage.snapshotCount === "number"
                  ? ` · ${ct("历史压缩 {n} 次", { n: usage.snapshotCount })}`
                  : ""}
              </p>
            ) : (
              <p className={styles.meta}>{ct("尚未压缩过历史上下文")}</p>
            )}
            <div className={styles.segments}>
              {usage.segments
                .filter((segment) => segment.name !== "input")
                .map((segment) => {
                  const pct = usage.window > 0
                    ? Math.min(100, Math.round((segment.tokens / usage.window) * 100))
                    : 0;
                  return (
                    <div
                      key={segment.name}
                      className={styles.segmentRow}
                      data-testid={`chat-context-segment-${segment.name}`}
                    >
                      <span className={styles.segmentName}>
                        {chatText(SEGMENT_LABELS[segment.name] ?? segment.name)}
                      </span>
                      <div className={styles.segmentBar}>
                        <div
                          className={styles.segmentFill}
                          style={{ width: `${pct}%` }}
                        />
                      </div>
                      <span className={styles.segmentValue}>
                        {formatTokens(segment.tokens)}
                      </span>
                    </div>
                  );
                })}
            </div>
            {resultText ? (
              <p className={styles.result} data-testid="chat-context-result">
                {resultText}
              </p>
            ) : null}
          </>
        )}
      </div>
    </Dialog>
  );
}
