import { useReportRuns, type ReportRunSummary } from "@/features/reports/api";
import { useChatT } from "@/lib/chatI18n";
import styles from "./ReportAttachmentStatus.module.css";

const ACTIVE = new Set(["queued", "running"]);
const DOWNLOADABLE = new Set(["done", "partial"]);

const STATUS_LABEL: Record<string, string> = {
  queued: "排队中",
  running: "提取中",
  done: "已完成",
  partial: "部分完成",
  failed: "提取失败",
  cancelled: "已取消",
};

const DOWNLOAD_FORMATS: ReadonlyArray<[string, string]> = [
  ["md", "Markdown"],
  ["docx", "DOCX"],
  ["json", "JSON"],
];

function downloadUrl(runId: string, format: string): string {
  return `/api/v1/reports/extractions/${encodeURIComponent(runId)}/download?format=${format}`;
}

/**
 * Chat-level delivery for a flood-report extraction. The attachment card
 * polls the report run started by the agent's tool call, then exposes the
 * rendered Markdown/DOCX/JSON download links directly under the file.
 */
export function ReportAttachmentStatus({ reportId }: { reportId: string }) {
  const ct = useChatT();
  const runs = useReportRuns(reportId, true, true);
  const run: ReportRunSummary | undefined = runs.data?.[0];
  const status = run?.status ?? "";
  const active = ACTIVE.has(status);
  const progress = typeof run?.progress === "number"
    ? Math.max(0, Math.min(100, Math.round(run.progress)))
    : 0;

  if (!run) {
    return (
      <div
        className={styles.root}
        data-testid="report-attachment-status"
        data-report-id={reportId}
        data-report-status="idle"
        aria-live="polite"
      >
        <span className={styles.dot} aria-hidden="true" />
        <span className={styles.label}>{ct("洪评报告")}</span>
        <span className={styles.meta}>{ct("已保存，等待提取")}</span>
      </div>
    );
  }

  return (
    <div
      className={styles.root}
      data-testid="report-attachment-status"
      data-report-id={reportId}
      data-report-run-id={run.runId}
      data-report-status={status}
      aria-live="polite"
    >
      <span
        className={`${styles.dot} ${active ? styles.dotActive : ""} ${
          status === "failed" ? styles.dotError : ""
        }`}
        aria-hidden="true"
      />
      <span className={styles.label}>{ct("洪评报告")}</span>
      <span
        className={`${styles.meta} ${
          status === "done" ? styles.metaDone : ""
        }`}
        title={run.errorText || undefined}
      >
        {ct(STATUS_LABEL[status] ?? (status || "未开始"))}
        {active && progress > 0 ? ` ${progress}%` : ""}
      </span>
      {active ? (
        <span
          className={styles.progress}
          role="progressbar"
          aria-label={ct("报告提取进度")}
          aria-valuemin={0}
          aria-valuemax={100}
          aria-valuenow={progress}
        >
          <span
            className={styles.progressFill}
            style={{ width: `${progress}%` }}
          />
        </span>
      ) : null}
      {DOWNLOADABLE.has(status) && run.runId ? (
        <span className={styles.downloads}>
          {DOWNLOAD_FORMATS.map(([format, label]) => (
            <a
              key={format}
              className={styles.download}
              data-testid={`report-download-${format}`}
              href={downloadUrl(run.runId, format)}
              target="_blank"
              rel="noreferrer"
              title={ct("下载 {format}", { format: label })}
            >
              {label}
            </a>
          ))}
        </span>
      ) : null}
    </div>
  );
}
