import { Button, StatusTag, Switch } from "@/components/ui";
import { useOperationsT } from "@/lib/operationsI18n";
import type { CronJobView } from "@/lib/api/wire";
import { describe, fmt } from "@/features/automation/form";
import styles from "./AutomationPage.module.css";

export interface CronJobRowProps {
  job: CronJobView;
  canWrite: boolean;
  readOnly: boolean;
  runPending: boolean;
  onShare: () => void;
  onRun: () => void;
  onToggle: () => void;
  onHistory: () => void;
  onEdit: () => void;
  onDelete: () => void;
}

/** 任务行：名称 + 类型/状态 + cron/上次 + 下次 + 开关 + 动作 (docs/52 §5). */
export function CronJobRow({
  job,
  canWrite,
  readOnly,
  runPending,
  onShare,
  onRun,
  onToggle,
  onHistory,
  onEdit,
  onDelete,
}: CronJobRowProps) {
  const ct = useOperationsT();
  const kind = job.schedule.startsWith("interval:")
    ? ct("间隔")
    : job.schedule.startsWith("once:") ? ct("单次") : "Cron";

  return (
    <article className={styles.row} data-testid="cron-row">
      <div className={styles.rowMain}>
        <div className={styles.rowTitle}>
          <b className={styles.name}>{job.name}</b>
          <StatusTag tone={job.enabled ? "green" : "neutral"}>
            {job.enabled ? ct("已启用") : ct("已暂停")}
          </StatusTag>
          <span className={styles.kind}>{kind}</span>
          {readOnly ? (
            <span
              className={styles.kind}
              data-testid="cron-readonly-tag"
            >
              {ct("共享只读")}
            </span>
          ) : null}
        </div>
        <div className={styles.rowMeta}>
          <code className={styles.schedule}>{job.schedule.replace(/^[a-z]+:/, "")}</code>
          <span>·</span>
          <span>{describe(job.schedule)}</span>
          <span>·</span>
          <span>{ct("上次 {time}", { time: fmt(job.lastRunAt) })}</span>
        </div>
        <div className={styles.instruction}>{job.text || "—"}</div>
      </div>

      <div className={styles.next}>
        <span className={styles.nextLabel}>{ct("下次执行")}</span>
        <b>{fmt(job.nextRunAt)}</b>
        <span className={styles.timezone}>{job.timezone}</span>
      </div>

      <div className={styles.rowActions}>
        <Switch
          checked={job.enabled}
          disabled={!canWrite}
          label={job.enabled ? ct("暂停任务") : ct("启用任务")}
          testId="cron-toggle"
          onChange={onToggle}
        />
        <Button
          size="sm"
          variant="secondary"
          data-testid="cron-run"
          disabled={!canWrite || runPending}
          loading={runPending}
          onClick={onRun}
        >
          {ct("立即执行")}
        </Button>
        <Button size="sm" variant="ghost" data-testid="cron-history" onClick={onHistory}>
          {ct("运行记录")}
        </Button>
        <Button size="sm" variant="ghost" data-testid="cron-edit" disabled={!canWrite} onClick={onEdit}>
          {ct("编辑")}
        </Button>
        {!readOnly ? (
          <Button
            size="sm"
            variant="ghost"
            data-testid="cron-share"
            onClick={onShare}
          >
            {ct("共享")}
          </Button>
        ) : null}
        <Button
          size="sm"
          variant="ghost"
          className={styles.danger}
          data-testid="cron-delete"
          disabled={!canWrite}
          onClick={onDelete}
        >
          {ct("删除")}
        </Button>
      </div>
    </article>
  );
}
