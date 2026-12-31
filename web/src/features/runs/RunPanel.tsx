/**
 * P1-06 run visibility, presented as live progress first and an optional
 * collapsed run history — not a permanent checklist of every finished run.
 */

import { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { apiErrorMessage } from "@/lib/api/client";
import { threads, teams } from "@/lib/api/endpoints";
import type { TraceEvent } from "@/lib/api/wire";
import { useChatT } from "@/lib/chatI18n";
import { Button } from "@/components/ui";
import {
  runKeys,
  useRetryRunStep,
  useRunSteps,
  useThreadAgentRuns,
  type AgentRunDto,
} from "./api";
import styles from "./RunPanel.module.css";

const KIND_LABEL: Record<string, string> = {
  main: "主运行",
  subagent: "子代理",
  team: "团队运行",
  team_member: "团队成员",
};

const STATE_LABEL: Record<string, string> = {
  pending: "等待开始",
  running: "正在执行",
  waiting_approval: "等待审批",
  waiting_input: "等待补充",
  completed: "已完成",
  failed: "失败",
  cancelled: "已取消",
  indeterminate: "结果待确认",
  skipped: "已跳过",
};

const ACTIVE_STATES = new Set([
  "pending", "running", "waiting_approval", "waiting_input",
]);

function duration(run: AgentRunDto): string {
  if (!run.startedAt) return "";
  const end = run.endedAt ?? Math.floor(Date.now() / 1000);
  const seconds = Math.max(0, end - run.startedAt);
  return seconds >= 60 ? `${Math.floor(seconds / 60)}m${seconds % 60}s` : `${seconds}s`;
}

interface DerivedStep {
  id: string;
  label: string;
  status: string;
  error?: { code?: string; message?: string } | null;
}

function deriveSteps(run: AgentRunDto, trace: TraceEvent[] | undefined): DerivedStep[] {
  const events = (trace ?? []).filter((event) => (
    event.runId === run.runId
    || (Boolean(run.taskId) && event.taskId === run.taskId)
    || (Boolean(run.planId) && event.planId === run.planId
      && (event.type.startsWith("delegation.") || event.type === "team.plan"))
  ));
  const map = new Map<string, DerivedStep>();
  for (const event of events) {
    const payload = (event.payload ?? {}) as Record<string, unknown>;
    const callId = String(
      payload.tool_call_id ?? payload.call_id ?? payload.delegation_id
      ?? payload.task_id ?? "",
    );
    if (!callId) continue;
    const current = map.get(callId) ?? {
      id: callId,
      label: String(
        payload.name ?? payload.tool ?? payload.agent_name ?? callId,
      ),
      status: "pending",
      error: null,
    };
    if (event.type === "tool.started" || event.type === "subagent.started"
      || event.type === "delegation.started") {
      current.status = "running";
      current.label = String(payload.name ?? payload.agent_name ?? current.label);
    } else if (event.type === "tool.completed" || event.type === "subagent.completed"
      || event.type === "delegation.ended" || event.type === "delegation.summary") {
      current.status = event.type === "delegation.ended"
        && payload.state === "dead" ? "failed" : "completed";
    } else if (event.type === "tool.failed" || event.type === "subagent.failed"
      || (event.type === "delegation.progress"
        && payload.phase === "finished" && payload.state === "dead")) {
      current.status = "failed";
      current.error = {
        code: String(payload.code ?? payload.reason ?? ""),
        message: String(payload.message ?? payload.summary ?? ""),
      };
    } else if (event.type === "tool.indeterminate") {
      current.status = "indeterminate";
      current.error = { code: "indeterminate", message: String(payload.message ?? "") };
    } else if (event.type === "subagent.waiting" || event.type === "approval.requested") {
      current.status = "waiting_approval";
    } else if (event.type === "subagent.cancelled") {
      current.status = "cancelled";
    }
    map.set(callId, current);
  }
  return [...map.values()];
}

function depthOf(run: AgentRunDto, byId: Map<string, AgentRunDto>): number {
  let depth = 0;
  let parentId = run.parentRunId;
  const seen = new Set([run.runId]);
  while (parentId && byId.has(parentId) && !seen.has(parentId) && depth < 4) {
    seen.add(parentId);
    depth += 1;
    parentId = byId.get(parentId)?.parentRunId ?? null;
  }
  return depth;
}

export function RunPanel({
  threadId, trace, readOnly = false,
}: {
  threadId: string;
  trace?: TraceEvent[];
  readOnly?: boolean;
}) {
  const ct = useChatT();
  const client = useQueryClient();
  const runsQuery = useThreadAgentRuns(threadId);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [showHistory, setShowHistory] = useState(false);
  const [error, setError] = useState("");
  const items = runsQuery.data?.items ?? [];
  const selected = items.find((run) => run.runId === selectedId) ?? null;
  const mainSteps = useRunSteps(selected?.kind === "main" ? selected.runId : null);
  const retry = useRetryRunStep();
  const transcriptThread = selected?.threadId && selected.threadId !== threadId
    ? selected.threadId : null;
  const transcript = useQuery({
    queryKey: ["run-transcript", transcriptThread],
    queryFn: () => threads.messages(transcriptThread as string),
    enabled: transcriptThread !== null,
  });
  if (!items.length) return null;

  const activeItems = items.filter((run) => ACTIVE_STATES.has(run.state));
  const historyItems = [...items].sort((left, right) => (
    (right.startedAt ?? right.updatedAt) - (left.startedAt ?? left.updatedAt)
  ));
  const byId = new Map(items.map((run) => [run.runId, run]));
  const stateText = (state: string) => ct(STATE_LABEL[state] ?? "未知状态");
  const titleOf = (run: AgentRunDto) => (
    run.task || run.agentName
    || (run.kind === "main" ? ct("对话运行") : ct(KIND_LABEL[run.kind] ?? run.kind))
  );
  const derived = selected ? deriveSteps(selected, trace) : [];
  const stepRows = selected?.kind === "main"
    ? (mainSteps.data?.items ?? []).map((step) => ({
        id: step.id,
        label: step.toolKey ?? step.toolCallId ?? step.id,
        status: step.status,
        error: step.error,
        retryable: step.retryable,
      }))
    : derived.map((step) => ({ ...step, retryable: false }));

  const toggleHistory = () => {
    if (showHistory && selected) {
      setSelectedId((current) => (
        current && !ACTIVE_STATES.has(selected.state) ? null : current
      ));
    }
    setShowHistory((current) => !current);
  };

  const cancelRun = async (run: AgentRunDto) => {
    setError("");
    try {
      if (run.kind === "main" && run.threadId && run.turnId) {
        await threads.stopTurn(run.threadId, run.turnId);
      } else if (run.kind === "team" && run.teamId) {
        await teams.stop(run.teamId, { scope: "room" });
      } else {
        return;
      }
      void client.invalidateQueries({ queryKey: runKeys.all });
    } catch (reason) {
      setError(apiErrorMessage(reason));
    }
  };

  const idleSummary = (
    <>
      <span className={styles.count} data-testid="run-counts">
        {ct("当前没有正在执行的任务")}
      </span>
      <button
        type="button"
        className={styles.historyToggle}
        data-testid="run-history-toggle"
        aria-expanded={showHistory}
        onClick={toggleHistory}
      >
        {ct("运行记录 {n}", { n: items.length })}
      </button>
    </>
  );

  if (!activeItems.length && !showHistory && !selected) {
    return (
      <section className={`${styles.panel} ${styles.idlePanel}`} data-testid="run-panel">
        <div className={styles.head}>{idleSummary}</div>
      </section>
    );
  }

  return (
    <section className={styles.panel} data-testid="run-panel">
      <header className={styles.head}>
        <div className={styles.headCopy}>
          <strong>{ct("当前进度")}</strong>
          <span className={styles.count} data-testid="run-counts">
            {activeItems.length
              ? ct("{n} 个任务进行中", { n: activeItems.length })
              : ct("当前没有正在执行的任务")}
          </span>
        </div>
        <button
          type="button"
          className={styles.historyToggle}
          data-testid="run-history-toggle"
          aria-expanded={showHistory}
          onClick={toggleHistory}
        >
          {showHistory
            ? ct("收起运行记录")
            : ct("运行记录 {n}", { n: items.length })}
        </button>
      </header>
      {activeItems.length ? (
        <div className={styles.activeList} data-testid="run-active">
          {activeItems.map((run) => {
            const open = selectedId === run.runId;
            return (
              <article
                key={run.runId}
                className={styles.activeCard}
                data-testid={`run-active-${run.runId}`}
                data-run-kind={run.kind}
                data-run-state={run.state}
              >
                <div className={styles.activeInfo}>
                  <span className={styles.pulse} aria-hidden="true" />
                  <div className={styles.activeCopy}>
                    <span className={styles.activeTitle}>{titleOf(run)}</span>
                    <span className={styles.meta}>
                      {stateText(run.state)} · {ct(KIND_LABEL[run.kind] ?? run.kind)}
                      {run.model ? ` · ${run.model}` : ""}{duration(run) ? ` · ${duration(run)}` : ""}
                    </span>
                  </div>
                </div>
                <button
                  type="button"
                  className={styles.link}
                  data-testid={`run-process-${run.runId}`}
                  aria-expanded={open}
                  onClick={() => setSelectedId(open ? null : run.runId)}
                >
                  {open ? ct("收起过程") : ct("查看过程")}
                </button>
              </article>
            );
          })}
        </div>
      ) : null}
      {showHistory ? (
        <div className={styles.list} data-testid="run-history">
          {historyItems.map((run) => (
            <button
              type="button"
              key={run.runId}
              className={`${styles.run} ${selectedId === run.runId ? styles.runActive : ""}`}
              data-testid={`run-row-${run.runId}`}
              data-run-kind={run.kind}
              data-run-state={run.state}
              style={{ paddingLeft: `${6 + Math.min(depthOf(run, byId), 4) * 14}px` }}
              onClick={() => setSelectedId(selectedId === run.runId ? null : run.runId)}
            >
              <span className={styles.runMain}>
                <span className={styles.runTitle}>{titleOf(run)}</span>
                <span className={styles.meta}>
                  {ct(KIND_LABEL[run.kind] ?? run.kind)}
                  {run.model ? ` · ${run.model}` : ""}{duration(run) ? ` · ${duration(run)}` : ""}
                  {run.usage?.inputTokens ? ` · ${run.usage.inputTokens}+${run.usage.outputTokens ?? 0}` : ""}
                </span>
              </span>
              <span className={styles.runState}>{stateText(run.state)}</span>
            </button>
          ))}
        </div>
      ) : null}
      {selected ? (
        <div className={styles.detail} data-testid="run-detail">
          <div className={styles.detailHead}>
            <strong className={styles.detailTitle}>{titleOf(selected)}</strong>
            <button
              type="button"
              className={styles.link}
              onClick={() => setSelectedId(null)}
            >
              {ct("收起")}
            </button>
          </div>
          <div className={styles.detailMeta}>
            <span>{stateText(selected.state)}</span>
            <span>{selected.runId}</span>
            {selected.taskId ? <span>{ct("任务 {id}", { id: selected.taskId })}</span> : null}
            {selected.planId ? <span>{ct("计划 {id}", { id: selected.planId })}</span> : null}
          </div>
          {selected.result?.summary ? (
            <p className={styles.result}>{selected.result.summary}</p>
          ) : null}
          {selected.error?.message || selected.error?.code ? (
            <p className={styles.error} data-testid="run-error">
              {selected.error.code ? `${selected.error.code}: ` : ""}
              {selected.error.message ?? ""}
            </p>
          ) : null}
          {selected.artifacts?.length ? (
            <ul className={styles.artifacts}>
              {selected.artifacts.map((item) => (
                <li key={item.artifactId ?? item.ref}>
                  {item.kind} · {item.artifactId} {item.ref}
                </li>
              ))}
            </ul>
          ) : null}
          {stepRows.length ? (
            <ul className={styles.steps} data-testid="run-steps">
              {stepRows.map((step) => (
                <li key={step.id} data-testid={`run-step-${step.id}`} data-step-status={step.status}>
                  <span>{step.label}</span>
                  <span className={styles.stepState}>{stateText(step.status)}</span>
                  {step.error?.message ? (
                    <span className={styles.error}>{step.error.code}: {step.error.message}</span>
                  ) : null}
                  {"retryable" in step && step.retryable && selected.kind === "main" ? (
                    <button
                      type="button"
                      className={styles.link}
                      data-testid={`run-retry-${step.id}`}
                      disabled={retry.isPending}
                      onClick={() => {
                        retry.mutateAsync({
                          runId: selected.runId, stepId: step.id,
                        }).catch((reason: unknown) => setError(apiErrorMessage(reason)));
                      }}
                    >
                      {ct("重试")}
                    </button>
                  ) : null}
                </li>
              ))}
            </ul>
          ) : null}
          {transcriptThread ? (
            <details className={styles.transcript} data-testid="run-transcript">
              <summary>{ct("子会话 transcript（只读）")}</summary>
              {transcript.isLoading ? <p>{ct("加载中…")}</p> : null}
              {((transcript.data as { items?: Array<{ messageId: string; role: string; content: string }> } | undefined)?.items ?? [])
                .slice(-12)
                .map((message) => (
                  <p key={message.messageId} className={styles.message}>
                    <b>{message.role}</b> {message.content}
                  </p>
                ))}
            </details>
          ) : null}
          {!readOnly && ACTIVE_STATES.has(selected.state)
            && (selected.kind === "main" || selected.kind === "team") ? (
              <div className={styles.actions}>
                <Button
                  size="sm"
                  variant="secondary"
                  data-testid="run-cancel"
                  onClick={() => void cancelRun(selected)}
                >
                  {ct("取消运行")}
                </Button>
              </div>
            ) : null}
          {error ? <p className={styles.error} role="alert">{error}</p> : null}
        </div>
      ) : null}
    </section>
  );
}
