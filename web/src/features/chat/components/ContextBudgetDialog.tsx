import { useEffect, useState } from "react";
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

const DROPPED_LABELS: Record<string, string> = {
  system: "系统提示",
  tools: "工具定义",
  skills: "技能索引",
  memory: "记忆召回",
  knowledge: "知识依据",
  summary: "历史摘要",
  recent: "最近消息",
  history: "更早历史",
  images: "图片",
};

function droppedText(
  items: Array<{ name: string; reason?: string; count?: number }>,
): string {
  return items.map((item) => {
    const label = chatText(DROPPED_LABELS[item.name] ?? item.name);
    const count = item.count && item.count > 1 ? ` ×${item.count}` : "";
    const reason = item.reason === "truncated" ? chatText("（截断）") : "";
    return `${label}${count}${reason}`;
  }).join(chatText("、"));
}

const SKIPPED_REASONS: Record<string, string> = {
  disabled: "已关闭",
  no_owner: "无归属",
};

function skippedText(
  items: Array<{ name: string; reason?: string; count?: number }>,
): string {
  return items.map((item) => {
    const label = chatText(DROPPED_LABELS[item.name] ?? item.name);
    const count = item.count && item.count > 1 ? ` ×${item.count}` : "";
    const reason = item.reason
      ? chatText(SKIPPED_REASONS[item.reason] ?? item.reason)
      : "";
    return reason ? `${label}（${reason}）${count}` : `${label}${count}`;
  }).join(chatText("、"));
}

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
  turnId,
}: {
  threadId: string | null;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  canWrite: boolean;
  onNotice: (message: string) => void;
  onError: (message: string) => void;
  /** Target turn whose actual model-request manifest should be shown. */
  turnId?: string | null;
}) {
  const ct = useChatT();
  const query = useThreadContext(threadId, open, undefined, turnId ?? null);
  const compact = useCompactThread();
  const [resultText, setResultText] = useState("");
  const refetchContext = query.refetch;

  useEffect(() => {
    // The header shares this query key. It may have cached an estimate before
    // the turn's request manifest was written, so opening the panel must ask
    // the server for the target turn's current actual record.
    if (open && threadId) void refetchContext();
  }, [open, threadId, turnId, refetchContext]);

  const usage = query.data;
  const ratio = contextPercent(usage);
  const hot = contextHot(ratio);
  const source = usage?.source ?? "estimate";
  const isActual = source === "manifest";
  const manifest = usage?.manifest ?? null;
  const retrieval = manifest?.retrieval;
  const retrievalMode = retrieval && typeof retrieval === "object"
    && "mode" in retrieval
    ? String((retrieval as Record<string, unknown>).mode ?? "")
    : "";

  function runCompact(strategy: "compress" | "clear") {
    if (!threadId) return;
    compact.mutate(
      { threadId, strategy },
      {
        onSuccess: (result) => {
          const degraded = result.degraded === true || !result.probesPassed;
          const degradedReason = result.degradedReason || ct("摘要探针校验失败");
          const text = result.strategy === "none"
            ? ct("当前上下文未超过阈值，无需压缩。")
            : ct(strategy === "clear"
              ? "已清理旧上下文：{before} → {after} tokens"
              : "已压缩上下文：{before} → {after} tokens", {
              before: result.beforeTokens,
              after: result.afterTokens,
            }) + (degraded
              ? ct("（摘要已降级：{reason}）", { reason: degradedReason })
              : "");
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
            <div className={styles.sourceRow}>
              <span
                className={isActual ? styles.sourceActual : styles.sourceEstimate}
                data-testid="chat-context-source"
              >
                {isActual
                  ? ct("实际模型请求")
                  : ct("估算（尚未记录真实请求 manifest）")}
              </span>
              {manifest?.turnId ? (
                <span className={styles.meta} data-testid="chat-context-manifest-turn">
                  {ct("回合 {turn} · 第 {round} 轮", {
                    turn: manifest.turnId,
                    round: manifest.round ?? 0,
                  })}
                </span>
              ) : null}
              {manifest?.scopeKind ? (
                <span className={styles.meta} data-testid="chat-context-scope">
                  {ct("范围 {kind}", { kind: manifest.scopeKind })}
                </span>
              ) : null}
              {retrievalMode ? (
                <span className={styles.meta} data-testid="chat-context-retrieval">
                  {ct("检索模式：{mode}", { mode: retrievalMode })}
                </span>
              ) : null}
            </div>
            {!isActual ? (
              <p className={styles.note} data-testid="chat-context-estimate-note">
                {ct("没有实际请求 manifest 时只能按当前设置估算，结果可能不同于真实请求。")}
              </p>
            ) : null}
            {manifest?.notice?.startsWith("approval_context_changed") ? (
              <p className={styles.warning} data-testid="chat-context-approval-notice">
                {ct("审批等待期间检测到设置/上下文变化；本次仍使用审批前的上下文。")}
              </p>
            ) : null}
            {manifest?.notice === "approval_checkpoint_missing" ? (
              <p className={styles.warning} data-testid="chat-context-approval-notice">
                {ct("未找到审批暂停检查点，本次恢复了当前上下文（已标记降级）。")}
              </p>
            ) : null}
            {manifest?.degradedReason ? (
              <p className={styles.warning} data-testid="chat-context-degraded">
                {ct("本次请求上下文标记为降级：{reason}", {
                  reason: manifest.degradedReason,
                })}
              </p>
            ) : null}
            {usage.dropped?.length ? (
              <p className={styles.warning} data-testid="chat-context-dropped">
                {ct("已丢弃：{items}", { items: droppedText(usage.dropped) })}
              </p>
            ) : null}
            {usage.skipped?.length ? (
              <p className={styles.note} data-testid="chat-context-skipped">
                {ct("已跳过：{items}", { items: skippedText(usage.skipped) })}
              </p>
            ) : null}
            {manifest ? (
              <p className={styles.meta} data-testid="chat-context-manifest-meta">
                {ct("请求模型：{model}", {
                  model: manifest.model || manifest.requestedModel || "?",
                })}
                {manifest.toolsTokens != null
                  ? ` · ${ct("工具定义 {n} tokens", { n: formatTokens(manifest.toolsTokens) })}`
                  : ""}
              </p>
            ) : null}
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
