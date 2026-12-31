/** P1-02 structured plan card: confirm by plan_id + revision, never prose. */

import { useState } from "react";
import { apiErrorMessage } from "@/lib/api/client";
import { useChatT } from "@/lib/chatI18n";
import { Button } from "@/components/ui";
import {
  useCancelPlan,
  useExecutePlan,
  useRevisePlan,
  useThreadPlans,
  type PlanTask,
  type PlanTaskInput,
  type PlanTaskStatus,
  type PlanView,
} from "./api";
import styles from "./PlanCard.module.css";

const TASK_ICON: Record<PlanTaskStatus, string> = {
  pending: "○",
  running: "◌",
  done: "✓",
  failed: "×",
  skipped: "–",
  needs_approval: "⏸",
};

const ACTIONABLE = new Set(["pending_confirmation", "confirmed", "executing"]);

function taskEditable(task: PlanTask): PlanTaskInput {
  return {
    id: task.taskId,
    task: task.description,
    dependsOn: task.deps,
    assignee: task.assignee || undefined,
    acceptance: task.acceptance,
    budget: task.budget,
    expectedArtifacts: task.expectedArtifacts,
    priority: task.priority,
  };
}

export function PlanCard({
  threadId, readOnly = false,
}: {
  threadId: string;
  readOnly?: boolean;
}) {
  const ct = useChatT();
  const query = useThreadPlans(threadId);
  const plan: PlanView | undefined = query.data?.items?.[0];
  const execute = useExecutePlan();
  const revise = useRevisePlan();
  const cancel = useCancelPlan();
  const [editing, setEditing] = useState(false);
  const [collapsed, setCollapsed] = useState(false);
  const [title, setTitle] = useState("");
  const [summary, setSummary] = useState("");
  const [tasksText, setTasksText] = useState("");
  const [error, setError] = useState("");
  if (!plan) return null;

  const busy = execute.isPending || revise.isPending || cancel.isPending;
  const planStatus = {
    pending_confirmation: ct("待确认"),
    confirmed: ct("已确认"),
    executing: ct("执行中"),
    completed: ct("已完成"),
    failed: ct("失败"),
    cancelled: ct("已取消"),
    superseded: ct("已过期"),
  }[plan.status] ?? plan.status;
  const taskStatus = {
    pending: ct("待开始"),
    running: ct("运行中"),
    done: ct("完成"),
    failed: ct("失败"),
    skipped: ct("跳过"),
    needs_approval: ct("等待审批"),
  } as Record<PlanTaskStatus, string>;
  const totalTasks = plan.tasks.length;
  const doneTasks = plan.tasks.filter((task) => task.status === "done").length;

  const openEditor = () => {
    setTitle(plan.title);
    setSummary(plan.summary);
    setTasksText(JSON.stringify(plan.tasks.map(taskEditable), null, 2));
    setError("");
    setEditing(true);
  };
  const onExecute = () => {
    setError("");
    execute.mutateAsync({
      planId: plan.planId, revision: plan.revision,
    }).catch((reason: unknown) => setError(apiErrorMessage(reason)));
  };
  const onCancel = () => {
    setError("");
    cancel.mutateAsync({
      planId: plan.planId, revision: plan.revision,
    }).catch((reason: unknown) => setError(apiErrorMessage(reason)));
  };
  const onSave = () => {
    setError("");
    let tasks: PlanTaskInput[];
    try {
      const parsed: unknown = JSON.parse(tasksText);
      if (!Array.isArray(parsed)) throw new Error("任务必须是数组");
      tasks = parsed as PlanTaskInput[];
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : ct("任务 JSON 无效"));
      return;
    }
    revise.mutateAsync({
      planId: plan.planId,
      baseRevision: plan.revision,
      payload: {
        title,
        summary,
        budget: plan.budget,
        tasks,
      },
    }).then(() => setEditing(false)).catch((reason: unknown) => {
      setError(apiErrorMessage(reason));
    });
  };

  return (
    <section className={styles.card} data-testid="plan-card">
      <header className={styles.head}>
        <div className={styles.titleRow}>
          <span className={styles.mark} aria-hidden="true">◇</span>
          <strong>{plan.title || ct("执行计划")}</strong>
          <span className={styles.version}>v{plan.revision}</span>
          <span className={styles.badge} data-plan-status={plan.status}>
            {planStatus}
          </span>
        </div>
        <div className={styles.headActions}>
          <span
            className={styles.progress}
            data-testid="plan-progress"
            data-complete={totalTasks > 0 && doneTasks === totalTasks}
          >
            {totalTasks > 0
              ? ct("任务 {done}/{total} 已完成", {
                  done: doneTasks, total: totalTasks,
                })
              : ct("任务")}
          </span>
          {plan.status === "pending_confirmation" ? (
            <span className={styles.meta}>{ct("确认计划后才会执行")}</span>
          ) : null}
          <button
            type="button"
            className={styles.collapse}
            data-testid="plan-collapse"
            aria-expanded={!collapsed}
            aria-label={collapsed ? ct("展开任务列表") : ct("收起任务列表")}
            title={collapsed ? ct("展开任务列表") : ct("收起任务列表")}
            onClick={() => setCollapsed((current) => !current)}
          >
            <svg
              className={`${styles.chevron} ${collapsed ? "" : styles.chevronOpen}`}
              viewBox="0 0 24 24"
              aria-hidden="true"
            >
              <path d="m9 6 6 6-6 6" />
            </svg>
          </button>
        </div>
      </header>
      {!collapsed && plan.summary ? <p className={styles.summary}>{plan.summary}</p> : null}
      {!collapsed ? <ol className={styles.tasks}>
        {plan.tasks.map((task) => (
          <li
            key={task.taskId}
            className={styles.task}
            data-testid={`plan-task-${task.taskId}`}
            data-task-status={task.status}
          >
            <span
              className={styles.taskIcon}
              aria-label={taskStatus[task.status]}
              title={taskStatus[task.status]}
            >
              {TASK_ICON[task.status] ?? "○"}
            </span>
            <div className={styles.taskBody}>
              <div className={styles.taskText} title={task.description}>
                <b>{task.taskId}</b> {task.description}
              </div>
              <small>
                {task.assignee ? `${ct("负责人")}: ${task.assignee}` : ""}
                {task.deps.length > 0
                  ? ` · ${ct("依赖")}: ${task.deps.join(", ")}`
                  : ""}
                {task.status === "needs_approval"
                  ? ` · ${ct("等待审批")}`
                  : ""}
              </small>
              {task.error?.message ? (
                <div className={styles.error}>
                  {task.error.code ? `${task.error.code}: ` : ""}
                  {task.error.message}
                </div>
              ) : null}
              {task.result?.summary ? (
                <div className={styles.result}>{task.result.summary}</div>
              ) : null}
            </div>
          </li>
        ))}
      </ol> : null}
      {!collapsed && plan.revisions.length > 1 ? (
        <div className={styles.history}>
          {plan.revisions.map((item) => (
            <span key={item.revision}>
              v{item.revision} {item.status}
            </span>
          ))}
        </div>
      ) : null}
      {editing ? (
        <div className={styles.editor} data-testid="plan-editor">
          <label>
            {ct("标题")}
            <input value={title} onChange={(event) => setTitle(event.target.value)} />
          </label>
          <label>
            {ct("目标摘要")}
            <textarea
              rows={2}
              value={summary}
              onChange={(event) => setSummary(event.target.value)}
            />
          </label>
          <label>
            {ct("任务 JSON")}
            <textarea
              rows={8}
              spellCheck={false}
              value={tasksText}
              onChange={(event) => setTasksText(event.target.value)}
            />
          </label>
          <div className={styles.actions}>
            <Button
              size="sm"
              data-testid="plan-revise-save"
              disabled={busy}
              onClick={onSave}
            >
              {ct("保存为新版本")}
            </Button>
            <Button
              size="sm"
              variant="secondary"
              onClick={() => setEditing(false)}
            >
              {ct("取消编辑")}
            </Button>
          </div>
        </div>
      ) : (
        <div className={styles.actions}>
          {!readOnly && plan.status === "pending_confirmation" ? (
            <Button
              size="sm"
              data-testid="plan-execute"
              disabled={busy}
              onClick={onExecute}
            >
              {ct("执行计划")}
            </Button>
          ) : null}
          {!readOnly && plan.status !== "cancelled"
            && plan.status !== "superseded" ? (
              <Button
                size="sm"
                variant="secondary"
                data-testid="plan-revise"
                disabled={busy}
                onClick={openEditor}
              >
                {ct("修改/重新规划")}
              </Button>
            ) : null}
          {!readOnly && ACTIONABLE.has(plan.status) ? (
            <Button
              size="sm"
              variant="secondary"
              data-testid="plan-cancel"
              disabled={busy}
              onClick={onCancel}
            >
              {ct("取消计划")}
            </Button>
          ) : null}
        </div>
      )}
      {error ? (
        <p className={styles.error} role="alert" data-testid="plan-error">
          {error}
        </p>
      ) : null}
    </section>
  );
}
