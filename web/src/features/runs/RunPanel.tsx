/**
 * P1-06 execution sidebar (DSH-style): collapsible subagent and background
 * task sections with live state, completion marks and inline run details.
 */

import { useEffect, useState } from "react";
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

const STATE_GLYPH: Record<string, string> = {
  pending: "○",
  running: "◌",
  waiting_approval: "⏸",
  waiting_input: "⏸",
  completed: "✓",
  failed: "×",
  cancelled: "–",
  skipped: "–",
  indeterminate: "?",
};

const ACTIVE_STATES = new Set([
  "pending", "running", "waiting_approval", "waiting_input",
]);

type RunSection = "subagents" | "background";

function stateTone(state: string): string {
  if (state === "completed") return "completed";
  if (state === "failed" || state === "indeterminate") return "failed";
  if (ACTIVE_STATES.has(state)) return "active";
  return "muted";
}

function StatusMark({
  state, label, small = false,
}: {
  state: string;
  label: string;
  small?: boolean;
}) {
  return (
    <span
      className={`${styles.status} ${styles[`status_${stateTone(state)}`]} ${
        small ? styles.statusSmall : ""
      }`}
      aria-label={label}
      title={label}
    >
      {STATE_GLYPH[state] ?? "○"}
    </span>
  );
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
  threadId, trace, readOnly = false, onClose, agentName, threadTitle,
}: {
  threadId: string;
  trace?: TraceEvent[];
  readOnly?: boolean;
  onClose?: () => void;
  agentName?: string;
  threadTitle?: string;
}) {
  const ct = useChatT();
  const client = useQueryClient();
  const runsQuery = useThreadAgentRuns(threadId);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [error, setError] = useState("");
  const [collapsed, setCollapsed] = useState<Record<RunSection, boolean>>({
    subagents: false,
    background: false,
  });
  const items = runsQuery.data?.pages.flatMap((page) => page.items) ?? [];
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

  useEffect(() => {
    setSelectedId(null);
    setError("");
  }, [threadId]);

  const newestFirst = (runs: AgentRunDto[]) => [...runs].sort((left, right) => (
    (right.startedAt ?? right.updatedAt) - (left.startedAt ?? left.updatedAt)
  ));
  const subagentRuns = newestFirst(items.filter((run) => (
    run.kind === "subagent" || run.kind === "team_member"
  )));
  const backgroundRuns = newestFirst(items.filter((run) => (
    run.kind === "team" || (run.kind === "main" && Boolean(run.planId))
  )));
  const stateText = (state: string) => ct(STATE_LABEL[state] ?? "未知状态");
  const relativeTime = (ts: number | null): string => {
    if (!ts) return "";
    const seconds = Math.max(0, Math.floor(Date.now() / 1000) - ts);
    if (seconds < 60) return ct("刚刚");
    if (seconds < 3_600) {
      return ct("{n} 分钟前", { n: Math.floor(seconds / 60) });
    }
    if (seconds < 86_400) {
      return ct("{n} 小时前", { n: Math.floor(seconds / 3_600) });
    }
    return ct("{n} 天前", { n: Math.floor(seconds / 86_400) });
  };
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

  const toggleSection = (section: RunSection) => {
    setCollapsed((current) => ({
      ...current, [section]: !current[section],
    }));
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

  const renderDetail = () => {
    if (!selected) return null;
    return (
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
                <StatusMark
                  state={step.status}
                  label={stateText(step.status)}
                  small
                />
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
    );
  };

  const renderRuns = (runs: AgentRunDto[], empty: string) => {
    if (!runs.length) return <p className={styles.empty}>{empty}</p>;
    return (
      <div className={styles.list}>
        {runs.map((run) => {
          const open = selectedId === run.runId;
          return (
            <div
              key={run.runId}
              className={styles.runItem}
              data-testid={`run-item-${run.runId}`}
            >
              <button
                type="button"
                className={`${styles.run} ${open ? styles.runActive : ""}`}
                data-testid={`run-row-${run.runId}`}
                data-run-kind={run.kind}
                data-run-state={run.state}
                aria-label={`${titleOf(run)} · ${stateText(run.state)}`}
                aria-expanded={open}
                onClick={() => {
                  setError("");
                  setSelectedId(open ? null : run.runId);
                }}
              >
                <StatusMark state={run.state} label={stateText(run.state)} />
                <span className={styles.runMain}>
                  <span className={styles.runTitle}>{titleOf(run)}</span>
                </span>
                <span className={styles.meta}>
                  {ACTIVE_STATES.has(run.state)
                    ? duration(run)
                    : relativeTime(run.startedAt)}
                </span>
                <svg
                  className={`${styles.chevron} ${open ? styles.chevronOpen : ""}`}
                  viewBox="0 0 24 24"
                  aria-hidden="true"
                >
                  <path d="m9 6 6 6-6 6" />
                </svg>
              </button>
              {open ? renderDetail() : null}
            </div>
          );
        })}
      </div>
    );
  };

  const renderSection = (
    section: RunSection, title: string, runs: AgentRunDto[], empty: string,
  ) => {
    const open = !collapsed[section];
    return (
      <section
        className={styles.section}
        data-testid={`run-section-${section}`}
      >
        <button
          type="button"
          className={styles.sectionHead}
          aria-expanded={open}
          onClick={() => toggleSection(section)}
        >
          <span className={styles.sectionTitle}>{title}</span>
          <span className={styles.sectionCount}>{runs.length}</span>
          <svg
            className={`${styles.chevron} ${open ? styles.chevronOpen : ""}`}
            viewBox="0 0 24 24"
            aria-hidden="true"
          >
            <path d="m9 6 6 6-6 6" />
          </svg>
        </button>
        {open ? renderRuns(runs, empty) : null}
      </section>
    );
  };

  return (
    <aside
      className={styles.rail}
      data-testid="run-panel"
      aria-label={ct("会话面板")}
    >
      <header className={styles.environment}>
        <div className={styles.envLabel}>{ct("环境")}</div>
        <div className={styles.envRow}>
          <svg className={styles.envIcon} viewBox="0 0 24 24" aria-hidden="true">
            <path d="m12 2 9 5v10l-9 5-9-5V7z" />
            <path d="m3 7 9 5 9-5M12 12v10" />
          </svg>
          <span className={styles.envName} title={agentName}>
            {agentName || ct("默认助手")}
          </span>
        </div>
        <div className={styles.envRow}>
          <svg className={styles.envIcon} viewBox="0 0 24 24" aria-hidden="true">
            <path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z" />
          </svg>
          <span className={styles.envPath} title={threadTitle}>
            {threadTitle || ct("当前会话")}
          </span>
        </div>
      </header>
      <div className={styles.body}>
        {renderSection(
          "subagents", ct("子智能体"), subagentRuns, ct("暂无子智能体"),
        )}
        {renderSection(
          "background", ct("后台任务"), backgroundRuns,
          ct("暂无后台任务（普通聊天回合不计入）"),
        )}
        {runsQuery.hasNextPage ? (
          <button
            type="button"
            className={styles.more}
            data-testid="runs-load-more"
            disabled={runsQuery.isFetchingNextPage}
            onClick={() => void runsQuery.fetchNextPage()}
          >
            {runsQuery.isFetchingNextPage
              ? ct("加载中…")
              : ct("加载更早")}
          </button>
        ) : null}
      </div>
      {onClose ? (
        <footer className={styles.footer}>
          <button
            type="button"
            className={styles.hide}
            data-testid="activity-hide"
            onClick={onClose}
          >
            <svg viewBox="0 0 24 24" aria-hidden="true">
              <path d="m6 15 6-6 6 6" />
            </svg>
            {ct("收起")}
          </button>
        </footer>
      ) : null}
    </aside>
  );
}
