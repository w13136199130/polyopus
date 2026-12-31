/** P1-04: per-thread opt-in auto-dispatch, scoped to Act conversations. */

import { useState } from "react";
import { apiErrorMessage } from "@/lib/api/client";
import type { ThreadSettings } from "@/lib/api/wire";
import { useChatT } from "@/lib/chatI18n";
import {
  useConfirmOrchestration,
  useDismissOrchestration,
  useOrchestrationDecisions,
} from "./orchestration";
import styles from "./OrchestrationControls.module.css";

export function OrchestrationControls({
  settings, mode, readOnly = false, onChange, threadId = null,
}: {
  settings: ThreadSettings;
  mode: "act" | "ask" | "plan";
  readOnly?: boolean;
  onChange: (patch: Partial<ThreadSettings>) => void;
  threadId?: string | null;
}) {
  const ct = useChatT();
  const [error, setError] = useState("");
  const dispatchMode = typeof settings.orchestrationMode === "string"
    ? settings.orchestrationMode : "off";
  const raw = settings.orchestrationBudget;
  const budget = raw && typeof raw === "object" && !Array.isArray(raw)
    ? raw as Record<string, unknown> : {};
  const maxTasks = typeof budget.maxTasks === "number"
    ? budget.maxTasks : 3;
  const isAct = mode === "act";
  const editable = isAct && !readOnly;
  const askEnabled = editable && dispatchMode === "ask" && Boolean(threadId);
  const decisions = useOrchestrationDecisions(threadId, askEnabled);
  const confirm = useConfirmOrchestration();
  const dismiss = useDismissOrchestration();
  // Only the newest decision may prompt. Resolving it (or any later turn)
  // must not resurrect an older pending proposal.
  const latest = decisions.data?.items[0];
  const pending = askEnabled && latest?.decision === "needs_confirmation"
    ? latest : undefined;
  const previewTasks = pending?.detail.previewTasks;
  const taskCount = Array.isArray(previewTasks)
    ? previewTasks.length : pending?.candidates.length ?? 0;
  const busy = confirm.isPending || dismiss.isPending;

  const resolve = async (action: "confirm" | "dismiss") => {
    if (!pending || !threadId) return;
    setError("");
    try {
      if (action === "confirm") {
        await confirm.mutateAsync({
          threadId, decisionId: pending.decisionId,
        });
      } else {
        await dismiss.mutateAsync({
          threadId, decisionId: pending.decisionId,
        });
      }
    } catch (reason) {
      setError(apiErrorMessage(reason));
    }
  };

  return (
    <div className={styles.wrap} data-testid="orchestration-controls">
      <div className={styles.bar}>
        <span className={styles.label}>{ct("任务拆分")}</span>
        <select
          aria-label={ct("任务拆分")}
          data-testid="orchestration-mode"
          value={dispatchMode}
          disabled={!editable}
          onChange={(event) => onChange({
            orchestrationMode: event.target.value,
          })}
        >
          <option value="off">{ct("不自动派发")}</option>
          <option value="ask">{ct("询问后派发")}</option>
          <option value="auto">{ct("自动派发")}</option>
        </select>
        {dispatchMode !== "off" ? (
          <label className={styles.budget}>
            <span>{ct("最多任务")}</span>
            <input
              type="number"
              min={1}
              max={8}
              data-testid="orchestration-max-tasks"
              value={maxTasks}
              disabled={!editable}
              onChange={(event) => {
                const value = Math.max(
                  1, Math.min(8, Number(event.target.value) || 1),
                );
                onChange({
                  orchestrationBudget: { ...budget, maxTasks: value },
                });
              }}
            />
          </label>
        ) : null}
        {!isAct ? (
          <span className={styles.paused} data-testid="orchestration-paused">
            {ct("仅 Act 可用")}
          </span>
        ) : null}
      </div>
      {isAct && dispatchMode !== "off" ? (
        <p className={styles.hint} data-testid="orchestration-scope">
          {ct("只决定是否拆分并行子任务；不会改变对话模式，也不会绕过工具审批。")}
        </p>
      ) : null}
      {!isAct ? (
        <p className={styles.hint} data-testid="orchestration-mode-hint">
          {ct("当前是 Ask / Plan 模式，自动派发已暂停；切回 Act 后才会生效。")}
        </p>
      ) : dispatchMode === "ask" ? (
        <p className={styles.hint} data-testid="orchestration-mode-hint">
          {ct("复杂任务会先征求确认，确认后才会创建子任务。")}
        </p>
      ) : dispatchMode === "auto" ? (
        <p className={styles.hint} data-testid="orchestration-mode-hint">
          {ct("复杂任务会自动创建子任务；工具仍按审批策略执行。")}
        </p>
      ) : null}
      {pending ? (
        <div className={styles.prompt} data-testid="orchestration-confirm">
          <span>
            {ct("已识别到可拆分的任务，是否派发 {n} 个并行任务？", {
              n: taskCount,
            })}
          </span>
          <div className={styles.promptActions}>
            <button
              type="button"
              data-testid="orchestration-confirm-yes"
              disabled={busy}
              onClick={() => void resolve("confirm")}
            >
              {ct("派发")}
            </button>
            <button
              type="button"
              data-testid="orchestration-confirm-no"
              disabled={busy}
              onClick={() => void resolve("dismiss")}
            >
              {ct("不派发")}
            </button>
          </div>
        </div>
      ) : null}
      {error ? (
        <p className={styles.error} role="alert" data-testid="orchestration-error">
          {error}
        </p>
      ) : null}
    </div>
  );
}
