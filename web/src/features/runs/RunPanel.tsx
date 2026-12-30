/** P1-06 run panel: live AgentRun list, real step states, transcript and actions. */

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

const ACTIVE_STATES = new Set([
  "pending", "running", "waiting_approval", "waiting_input",
]);

function iconOf(status: string): string {
  if (status === "completed") return "✓";
  if (status === "failed") return "×";
  if (status === "running") return "◌";
  if (status === "waiting_approval" || status === "waiting_input") return "⏸";
  if (status === "indeterminate") return "?";
  if (status === "skipped" || status === "cancelled") return "–";
  return "○";
}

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
  const active = items.filter((run) => ACTIVE_STATES.has(run.state)).length;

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

  return (
    <section className={styles.panel} data-testid="run-panel">
      <header className={styles.head}>
        <strong>{ct("运行")}</strong>
        <span className={styles.count} data-testid="run-counts">
          {ct("运行中 {running} · 已结束 {ended}", {
            running: active, ended: items.length - active,
          })}
        </span>
      </header>
      <div className={styles.list}>
        {items.map((run) => (
          <button
            type="button"
            key={run.runId}
            className={`${styles.run} ${selectedId === run.runId ? styles.runActive : ""}`}
            data-testid={`run-row-${run.runId}`}
            data-run-kind={run.kind}
            data-run-state={run.state}
            onClick={() => setSelectedId(run.runId)}
          >
            <span className={styles.icon} aria-label={run.state}>{iconOf(run.state)}</span>
            <span className={styles.runMain}>
              <b>{ct(KIND_LABEL[run.kind] ?? run.kind)}</b>
              {" "}{run.task || run.agentName || run.runId}
            </span>
            <span className={styles.meta}>
              {run.model ? `${run.model} · ` : ""}{duration(run)}
              {run.usage?.inputTokens ? ` · ${run.usage.inputTokens}+${run.usage.outputTokens ?? 0}` : ""}
            </span>
          </button>
        ))}
      </div>
      {selected ? (
        <div className={styles.detail} data-testid="run-detail">
          <div className={styles.detailMeta}>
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
                  <span className={styles.stepIcon}>{iconOf(step.status)}</span>
                  <span>{step.label}</span>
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
