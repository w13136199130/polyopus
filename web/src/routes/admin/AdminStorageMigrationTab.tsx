/** Admin storage migrations: file sync, full hot migration, rollback, recycle area. */
import { apiErrorMessage } from "@/lib/api/client";

import { useEffect, useRef, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { Button, Dialog, Tabs } from "@/components/ui";
import {
  useCancelStorageMigration,
  useCancelStorageMigrationRun,
  usePurgeAllStorageTrash,
  usePurgeStorageTrash,
  useRestoreStorageTrash,
  useStartStorageMigration,
  useStartStorageMigrationRun,
  useStartStorageRollback,
  useStorageMigration,
  useStorageMigrationRun,
  useStorageMigrationRuns,
  useStorageMigrations,
  useStorageTrash,
} from "@/features/admin/api";
import type {
  MigrationRun,
  MigrationRunStatus,
  MigrationStepStatus,
  StorageMigrationCategory,
  StorageMigrationDirection,
  StorageMigrationStatus,
  StorageSnapshot,
  StorageBackendRow,
  StorageTrashRow,
} from "@/lib/api/wire";
import { adminOpsText, useAdminOpsT } from "@/lib/adminOpsI18n";
import styles from "./AdminConfig.module.css";

export type MigrationSubTab = "files" | "full" | "rollback" | "trash";

const STORAGE_MIGRATION_CATEGORIES: Array<{
  key: StorageMigrationCategory;
  label: string;
}> = [
  { key: "attachments", label: "附件" },
  { key: "exports", label: "导出文件" },
  { key: "plugins", label: "插件包与 UI" },
  { key: "workspace", label: "工作区文件" },
];

function allMigrationCategories(): StorageMigrationCategory[] {
  return STORAGE_MIGRATION_CATEGORIES.map((item) => item.key);
}

function normalizeMigrationCategories(
  values: readonly string[] | null | undefined,
): StorageMigrationCategory[] {
  if (!values) return allMigrationCategories();
  const selected = STORAGE_MIGRATION_CATEGORIES
    .map((item) => item.key)
    .filter((key) => values.includes(key));
  return selected.length > 0 ? selected : allMigrationCategories();
}

function toggleCategoryIn(
  current: StorageMigrationCategory[],
  key: StorageMigrationCategory,
): StorageMigrationCategory[] {
  if (current.includes(key)) {
    return current.filter((item) => item !== key);
  }
  return STORAGE_MIGRATION_CATEGORIES
    .map((item) => item.key)
    .filter((item) => item === key || current.includes(item));
}

function normalizeDirection(
  value: string | undefined,
): StorageMigrationDirection {
  return value === "s3_to_local" ? "s3_to_local" : "local_to_s3";
}

const TRASH_PAGE_SIZE = 20;

function bytes(value: number): string {
  if (value < 1024) return `${value} B`;
  if (value < 1024 ** 2) return `${(value / 1024).toFixed(1)} KB`;
  if (value < 1024 ** 3) return `${(value / 1024 ** 2).toFixed(1)} MB`;
  return `${(value / 1024 ** 3).toFixed(2)} GB`;
}

function formatClock(value: number | null | undefined): string {
  if (!value) return "—";
  try {
    return new Date(value * 1000).toLocaleString();
  } catch {
    return "—";
  }
}

function formatDuration(
  startedAt: number | null | undefined,
  finishedAt: number | null | undefined,
): string {
  if (!startedAt) return "";
  const end = finishedAt || Math.floor(Date.now() / 1000);
  const seconds = Math.max(0, end - startedAt);
  if (seconds < 60) return `${seconds}s`;
  const minutes = Math.floor(seconds / 60);
  const rest = seconds % 60;
  if (minutes < 60) return `${minutes}m ${rest}s`;
  const hours = Math.floor(minutes / 60);
  return `${hours}h ${minutes % 60}m`;
}

function summaryNumber(value: unknown): number {
  return typeof value === "number" && Number.isFinite(value) ? value : 0;
}

function summaryFileCopied(value: unknown): number {
  if (!value || typeof value !== "object") return 0;
  return Object.values(value as Record<string, unknown>).reduce<number>(
    (total, item) => {
      if (!item || typeof item !== "object") return total;
      return total + summaryNumber((item as Record<string, unknown>).copied);
    },
    0,
  );
}

function runMetrics(run: MigrationRun, mode: "forward" | "rollback") {
  const summary = run.summary || {};
  if (mode === "rollback") {
    const reverse = summary.dbReverse as Record<string, unknown> | undefined;
    return [
      {
        label: adminOpsText("累计数据库行"),
        value: String(summaryNumber(reverse?.totalRows)),
      },
      {
        label: adminOpsText("复制文件"),
        value: String(summaryFileCopied(summary.fileReverse)),
      },
    ];
  }
  return [
    {
      label: adminOpsText("累计数据库行"),
      value: String(
        summaryNumber(summary.dbInitialRows)
        + summaryNumber(summary.dbFinalRows),
      ),
    },
    {
      label: adminOpsText("复制文件"),
      value: String(summaryFileCopied(summary.fileInitial)),
    },
  ];
}

function messageOf(error: unknown): string {
  return apiErrorMessage(error);
}

function migrationStatusLabel(status: StorageMigrationStatus): string {
  if (status === "pending") return adminOpsText("排队中");
  if (status === "running") return adminOpsText("迁移中");
  if (status === "done") return adminOpsText("已完成");
  if (status === "cancelled") return adminOpsText("已取消");
  if (status === "failed") return adminOpsText("失败");
  return adminOpsText("已终止");
}

function migrationTone(status: StorageMigrationStatus): string {
  if (status === "done") return styles.badgeGreen;
  if (status === "failed" || status === "dead") return styles.badgeRed;
  if (status === "running" || status === "pending") return styles.badgeBlue;
  return styles.badgeNeutral;
}

function migrationRunStatusLabel(status: MigrationRunStatus): string {
  if (status === "queued") return adminOpsText("排队中");
  if (status === "running") return adminOpsText("迁移中");
  if (status === "done") return adminOpsText("已完成");
  if (status === "failed") return adminOpsText("失败");
  return adminOpsText("已取消");
}

function migrationRunTone(status: MigrationRunStatus): string {
  if (status === "done") return styles.badgeGreen;
  if (status === "failed") return styles.badgeRed;
  if (status === "running" || status === "queued") return styles.badgeBlue;
  return styles.badgeNeutral;
}

function migrationStepStatusLabel(status: MigrationStepStatus): string {
  if (status === "pending") return adminOpsText("待执行");
  if (status === "running") return adminOpsText("运行中");
  if (status === "done") return adminOpsText("已完成");
  if (status === "failed") return adminOpsText("失败");
  if (status === "skipped") return adminOpsText("已跳过");
  return adminOpsText("已取消");
}

function migrationStepTone(status: MigrationStepStatus): string {
  if (status === "done") return styles.badgeGreen;
  if (status === "failed") return styles.badgeRed;
  if (status === "running") return styles.badgeBlue;
  return styles.badgeNeutral;
}

function migrationStepDotTone(status: MigrationStepStatus): string {
  if (status === "done" || status === "skipped") return styles.migrationStepDotDone;
  if (status === "failed") return styles.migrationStepDotFailed;
  if (status === "running") return styles.migrationStepDotRunning;
  return styles.migrationStepDotPending;
}

function runPercent(run: MigrationRun | null | undefined): number {
  if (!run || run.steps.length === 0) return 0;
  const done = run.steps.reduce((total, step) => {
    if (step.status === "done" || step.status === "skipped") return total + 1;
    if (step.status === "running") {
      return total + Math.max(0, Math.min(1, step.progress || 0));
    }
    return total;
  }, 0);
  return Math.round((done / run.steps.length) * 100);
}

function runActiveStep(run: MigrationRun | null | undefined): string {
  if (!run) return "";
  const active = run.steps.find((step) => step.status === "running")
    ?? run.steps.find((step) => step.stepKey === run.currentStep);
  return active ? active.title : "";
}

export function AdminStorageMigrationTab({
  snapshot,
  backends,
  sub,
  onSubChange,
  onNotice,
  onError,
}: {
  snapshot?: StorageSnapshot;
  backends: StorageBackendRow[];
  sub: MigrationSubTab;
  onSubChange: (next: MigrationSubTab) => void;
  onNotice: (message: string) => void;
  onError: (message: string) => void;
}) {
  const ct = useAdminOpsT();
  const queryClient = useQueryClient();
  const migrations = useStorageMigrations();
  const startMigration = useStartStorageMigration();
  const cancelMigration = useCancelStorageMigration();
  const migrationRuns = useStorageMigrationRuns();
  const startMigrationRun = useStartStorageMigrationRun();
  const cancelMigrationRun = useCancelStorageMigrationRun();
  const startRollback = useStartStorageRollback();
  const trashQuery = useStorageTrash(sub === "trash");
  const restoreTrash = useRestoreStorageTrash();
  const purgeTrash = usePurgeStorageTrash();
  const purgeAllTrash = usePurgeAllStorageTrash();

  const [fileDirection, setFileDirection] = useState<StorageMigrationDirection>(
    "local_to_s3",
  );
  const [fileCategories, setFileCategories] = useState<
    StorageMigrationCategory[]
  >(allMigrationCategories);
  const [fileDelete, setFileDelete] = useState(false);
  const [fileDryRun, setFileDryRun] = useState(false);
  const [activeJobId, setActiveJobId] = useState<string | null>(null);
  const [forwardTargetUrl, setForwardTargetUrl] = useState("");
  const [targetUrlInitialized, setTargetUrlInitialized] = useState(false);
  const [forwardApplySwitch, setForwardApplySwitch] = useState(false);
  const [forwardDirection, setForwardDirection] = useState<StorageMigrationDirection>(
    "local_to_s3",
  );
  const [forwardCategories, setForwardCategories] = useState<
    StorageMigrationCategory[]
  >(allMigrationCategories);
  const [forwardDelete, setForwardDelete] = useState(false);
  const [activeRunId, setActiveRunId] = useState<string | null>(null);
  const [rollbackApplySwitch, setRollbackApplySwitch] = useState(true);
  const [rollbackCategories, setRollbackCategories] = useState<
    StorageMigrationCategory[]
  >(allMigrationCategories);
  const [activeRollbackRunId, setActiveRollbackRunId] = useState<string | null>(
    null,
  );
  const [trashCategory, setTrashCategory] = useState<
    "all" | StorageMigrationCategory
  >("all");
  const [trashSearch, setTrashSearch] = useState("");
  const [trashPage, setTrashPage] = useState(1);
  const [purgeRowTarget, setPurgeRowTarget] = useState<StorageTrashRow | null>(
    null,
  );
  const [purgeFilteredOpen, setPurgeFilteredOpen] = useState(false);
  const statusRef = useRef<Record<string, string>>({});
  const fileFormHydratedRef = useRef<string>("");
  const forwardFormHydratedRef = useRef<string>("");
  const rollbackFormHydratedRef = useRef<string>("");

  const latestJob = migrations.data?.items[0] ?? null;
  const observedJobId = activeJobId ?? latestJob?.jobId ?? null;
  const migrationQuery = useStorageMigration(observedJobId);
  const currentJob = migrationQuery.data
    ?? migrations.data?.items.find((job) => job.jobId === observedJobId)
    ?? latestJob;
  const migrationRunning = currentJob?.status === "pending"
    || currentJob?.status === "running";
  const currentSummary = currentJob?.summary ?? null;
  const progressPercent = currentJob?.status === "done"
    ? 100
    : Math.max(
      0, Math.min(100, currentJob?.progress?.percent ?? 0),
    );

  const runItems = migrationRuns.data?.items ?? [];
  const latestRun = runItems.find((run) => run.kind !== "pg_to_sqlite") ?? null;
  const observedRunId = activeRunId ?? latestRun?.runId ?? null;
  const runQuery = useStorageMigrationRun(observedRunId);
  const currentRun = runQuery.data
    ?? runItems.find((run) => run.runId === observedRunId)
    ?? latestRun;
  const runActive = currentRun?.status === "queued"
    || currentRun?.status === "running";

  const latestRollbackRun = runItems.find(
    (run) => run.kind === "pg_to_sqlite",
  ) ?? null;
  const observedRollbackRunId = activeRollbackRunId
    ?? latestRollbackRun?.runId ?? null;
  const rollbackRunQuery = useStorageMigrationRun(observedRollbackRunId);
  const currentRollback = rollbackRunQuery.data
    ?? runItems.find((run) => run.runId === observedRollbackRunId)
    ?? latestRollbackRun;
  const rollbackActive = currentRollback?.status === "queued"
    || currentRollback?.status === "running";
  const trashRows = trashQuery.data?.items ?? [];
  const database = snapshot?.database;
  const runtimeIsPostgres = database?.driver === "postgresql";
  const defaultBackend = backends.find((item) => item.isDefault) ?? null;
  const currentStorageKind: "local" | "s3" = defaultBackend?.kind === "s3"
    ? "s3" : "local";
  const hasActiveS3Backend = backends.some(
    (item) => item.kind === "s3" && item.status === "active",
  );
  const fileDirectionUnavailable = fileDirection === "s3_to_local"
    ? currentStorageKind !== "s3"
    : (currentStorageKind === "s3" || !hasActiveS3Backend);
  const fileDirectionUnavailableReason = fileDirection === "s3_to_local"
    ? ct("当前默认存储是本地目录，无法执行「对象存储 → 本地」；请选择「本地 → 对象存储」。")
    : currentStorageKind === "s3"
      ? ct("当前默认存储已是对象存储，无法再次执行「本地 → 对象存储」；请选择「对象存储 → 本地」。")
      : ct("尚未配置可用的 S3 对象存储后端，无法执行「本地 → 对象存储」。");
  const rollbackTargetValue = database?.sqlitePath || snapshot?.db.path || "";

  const trashTotalSize = trashRows.reduce(
    (total, row) => total + Math.max(0, row.size || 0), 0,
  );
  const trashCategoryCounts = STORAGE_MIGRATION_CATEGORIES.reduce<
    Record<StorageMigrationCategory, number>
  >(
    (counts, item) => ({
      ...counts,
      [item.key]: trashRows.filter((row) => row.category === item.key).length,
    }),
    {
      attachments: 0,
      exports: 0,
      plugins: 0,
      workspace: 0,
    },
  );
  const normalizedTrashSearch = trashSearch.trim().toLowerCase();
  const filteredTrashRows = trashRows.filter((row) => {
    if (trashCategory !== "all" && row.category !== trashCategory) return false;
    if (!normalizedTrashSearch) return true;
    return (
      row.key.toLowerCase().includes(normalizedTrashSearch)
      || row.trashId.toLowerCase().includes(normalizedTrashSearch)
      || row.reason.toLowerCase().includes(normalizedTrashSearch)
    );
  });
  const trashTotalPages = Math.max(
    1, Math.ceil(filteredTrashRows.length / TRASH_PAGE_SIZE),
  );
  const safeTrashPage = Math.min(trashPage, trashTotalPages);
  const pagedTrashRows = filteredTrashRows.slice(
    (safeTrashPage - 1) * TRASH_PAGE_SIZE,
    safeTrashPage * TRASH_PAGE_SIZE,
  );

  useEffect(() => {
    if (targetUrlInitialized || !database) return;
    setForwardTargetUrl(database.postgresUrl || "");
    setTargetUrlInitialized(true);
  }, [database, targetUrlInitialized]);

  useEffect(() => {
    if (!latestJob || fileFormHydratedRef.current === latestJob.jobId) return;
    fileFormHydratedRef.current = latestJob.jobId;
    setFileDirection(normalizeDirection(latestJob.direction));
    setFileCategories(normalizeMigrationCategories(latestJob.categories));
    setFileDelete(Boolean(latestJob.delete));
    setFileDryRun(Boolean(latestJob.dryRun));
  }, [latestJob]);

  useEffect(() => {
    if (!latestRun || forwardFormHydratedRef.current === latestRun.runId) return;
    forwardFormHydratedRef.current = latestRun.runId;
    setForwardApplySwitch(Boolean(latestRun.options.applySwitch));
    setForwardDirection(normalizeDirection(latestRun.options.fileDirection));
    setForwardCategories(
      normalizeMigrationCategories(latestRun.options.categories),
    );
    setForwardDelete(Boolean(latestRun.options.delete));
  }, [latestRun]);

  useEffect(() => {
    if (
      !latestRollbackRun
      || rollbackFormHydratedRef.current === latestRollbackRun.runId
    ) {
      return;
    }
    rollbackFormHydratedRef.current = latestRollbackRun.runId;
    setRollbackApplySwitch(Boolean(latestRollbackRun.options.applySwitch));
    setRollbackCategories(
      normalizeMigrationCategories(latestRollbackRun.options.categories),
    );
  }, [latestRollbackRun]);

  useEffect(() => {
    setTrashPage(1);
  }, [trashCategory, trashSearch]);

  useEffect(() => {
    const track = (
      key: string,
      status: string | undefined,
      notify: (status: string) => void,
    ) => {
      if (!status) return;
      const previous = statusRef.current[key];
      statusRef.current[key] = status;
      if (!previous || previous === status) return;
      notify(status);
    };
    const refresh = () => {
      void queryClient.invalidateQueries({ queryKey: ["admin-storage"] });
      void queryClient.invalidateQueries({
        queryKey: ["admin-storage-migration-runs"],
      });
      void queryClient.invalidateQueries({
        queryKey: ["admin-storage-migrations"],
      });
    };
    if (currentJob?.jobId) {
      track(`file:${currentJob.jobId}`, currentJob.status, (status) => {
        if (status === "done") {
          refresh();
          onNotice(ct("文件迁移并校验完成"));
        } else if (status === "failed") {
          refresh();
          onError(ct("文件迁移失败：{error}", {
            error: currentJob.error || ct("未知错误"),
          }));
        }
      });
    }
    if (currentRun?.runId) {
      track(`forward:${currentRun.runId}`, currentRun.status, (status) => {
        if (status === "done") {
          refresh();
          onNotice(currentRun.options.applySwitch
            ? ct("完整热迁移完成，配置已切换到 PostgreSQL，请重启服务后生效。")
            : ct("完整热迁移与校验已完成，配置未切换。"));
        } else if (status === "failed") {
          refresh();
          onError(ct("完整热迁移失败：{error}", {
            error: currentRun.error || ct("未知错误"),
          }));
        }
      });
    }
    if (currentRollback?.runId) {
      track(
        `rollback:${currentRollback.runId}`,
        currentRollback.status,
        (status) => {
          if (status === "done") {
            refresh();
            onNotice(currentRollback.options.applySwitch
              ? ct("回滚完成，配置已切换到 SQLite，请重启服务后生效。")
              : ct("回滚与校验已完成，配置未切换。"));
          } else if (status === "failed") {
            refresh();
            onError(ct("回滚失败：{error}", {
              error: currentRollback.error || ct("未知错误"),
            }));
          }
        },
      );
    }
  }, [
    currentJob?.jobId,
    currentJob?.status,
    currentJob?.error,
    currentRun?.runId,
    currentRun?.status,
    currentRun?.error,
    currentRun?.options.applySwitch,
    currentRollback?.runId,
    currentRollback?.status,
    currentRollback?.error,
    currentRollback?.options.applySwitch,
    ct,
    onError,
    onNotice,
    queryClient,
  ]);


  function migrationCategoryLabel(key: StorageMigrationCategory): string {
    const item = STORAGE_MIGRATION_CATEGORIES.find((entry) => entry.key === key);
    return item ? ct(item.label) : key;
  }

  async function startFileMigration() {
    if (fileDirectionUnavailable) {
      onError(fileDirectionUnavailableReason);
      return;
    }
    if (fileCategories.length === 0) {
      onError(ct("请至少选择一个文件类别"));
      return;
    }
    try {
      const job = await startMigration.mutateAsync({
        direction: fileDirection,
        categories: fileCategories,
        delete: fileDelete,
        dryRun: fileDryRun,
      });
      setActiveJobId(job.jobId);
      onNotice(ct("已提交文件迁移任务"));
    } catch (error) {
      onError(messageOf(error));
    }
  }

  async function cancelFileMigration() {
    if (!currentJob) return;
    try {
      const job = await cancelMigration.mutateAsync(currentJob.jobId);
      setActiveJobId(job.jobId);
      onNotice(ct("已取消文件迁移任务"));
    } catch (error) {
      onError(messageOf(error));
    }
  }

  async function startForwardMigration() {
    if (runtimeIsPostgres) {
      onError(ct("当前已运行 PostgreSQL，无法再次从 SQLite 执行完整热迁移；如需重新迁移，请先回滚到 SQLite。"));
      return;
    }
    if (!forwardTargetUrl.trim() && !database?.postgresConfigured) {
      onError(ct("请填写目标 PostgreSQL 连接串"));
      return;
    }
    if (forwardCategories.length === 0) {
      onError(ct("请至少选择一个文件类别"));
      return;
    }
    try {
      const run = await startMigrationRun.mutateAsync({
        targetDatabaseUrl: forwardTargetUrl.trim() || undefined,
        applySwitch: forwardApplySwitch,
        fileDirection: forwardDirection,
        categories: forwardCategories,
        delete: forwardDelete,
      });
      setActiveRunId(run.runId);
      onNotice(ct("已提交完整迁移任务"));
    } catch (error) {
      onError(messageOf(error));
    }
  }

  async function cancelForwardMigration() {
    if (!currentRun) return;
    try {
      const run = await cancelMigrationRun.mutateAsync(currentRun.runId);
      setActiveRunId(run.runId);
      onNotice(ct("已取消文件迁移任务"));
    } catch (error) {
      onError(messageOf(error));
    }
  }

  async function startRollbackMigration() {
    if (rollbackCategories.length === 0) {
      onError(ct("请至少选择一个文件类别"));
      return;
    }
    try {
      const run = await startRollback.mutateAsync({
        targetSqlitePath: rollbackTargetValue || undefined,
        applySwitch: rollbackApplySwitch,
        categories: rollbackCategories,
        delete: true,
      });
      setActiveRollbackRunId(run.runId);
      onNotice(ct("已提交回滚任务"));
    } catch (error) {
      onError(messageOf(error));
    }
  }

  async function cancelRollbackMigration() {
    if (!currentRollback) return;
    try {
      const run = await cancelMigrationRun.mutateAsync(currentRollback.runId);
      setActiveRollbackRunId(run.runId);
      onNotice(ct("已取消文件迁移任务"));
    } catch (error) {
      onError(messageOf(error));
    }
  }

  async function restoreTrashItem(row: StorageTrashRow) {
    try {
      await restoreTrash.mutateAsync(row.trashId);
      onNotice(ct("已恢复回收区文件 {key}", { key: row.key }));
    } catch (error) {
      onError(messageOf(error));
    }
  }

  async function purgeTrashItem() {
    if (!purgeRowTarget) return;
    try {
      await purgeTrash.mutateAsync(purgeRowTarget.trashId);
      onNotice(ct("已永久清理回收区文件 {key}", {
        key: purgeRowTarget.key,
      }));
      setPurgeRowTarget(null);
    } catch (error) {
      onError(messageOf(error));
    }
  }

  function askPurgeFilteredTrash() {
    if (filteredTrashRows.length === 0) return;
    setPurgeFilteredOpen(true);
  }

  async function purgeFilteredTrash() {
    const count = filteredTrashRows.length;
    if (count === 0) return;
    try {
      const result = await purgeAllTrash.mutateAsync({
        category: trashCategory === "all" ? undefined : trashCategory,
        search: trashSearch.trim() || undefined,
      });
      onNotice(ct("已永久清理 {count} 个回收区对象", {
        count: result.purged,
      }));
      if (result.failed > 0) {
        onError(ct("有 {count} 个回收区对象清理失败", {
          count: result.failed,
        }));
      }
      setPurgeFilteredOpen(false);
    } catch (error) {
      onError(messageOf(error));
    }
  }

  function renderRunStatus(run: MigrationRun, mode: "forward" | "rollback") {
    const percent = runPercent(run);
    const active = mode === "forward" ? runActive : rollbackActive;
    const activeStep = runActiveStep(run);
    const elapsed = formatDuration(run.startedAt, run.finishedAt);
    const metrics = run.status === "done" ? runMetrics(run, mode) : [];
    const completionTitle = mode === "forward"
      ? ct("完整热迁移完成")
      : ct("回滚完成");
    const completionText = mode === "forward"
      ? (run.options.applySwitch
        ? ct("迁移与校验已全部通过，配置已切换到 PostgreSQL；请重启服务后生效。")
        : ct("迁移与校验已全部通过，配置文件未切换。"))
      : (run.options.applySwitch
        ? ct("回滚与校验已全部通过，配置已切换到 SQLite；请重启服务后生效。")
        : ct("回滚与校验已全部通过，配置文件未切换。"));
    const onCancel = mode === "forward"
      ? () => void cancelForwardMigration()
      : () => void cancelRollbackMigration();
    return (
      <div
        className={`${styles.migrationRunCard} ${
          active ? styles.migrationRunCardActive : ""
        }`}
        data-testid={mode === "forward"
          ? "storage-coordinator-status" : "storage-rollback-status"}
        data-status={run.status}
      >
        <div className={styles.migrationRunHead}>
          <div className={styles.migrationRunTitle}>
            <b>{mode === "forward" ? ct("最近迁移") : ct("最近回滚")}</b>
            <span className={`${styles.badge} ${migrationRunTone(run.status)}`}>
              {migrationRunStatusLabel(run.status)}
            </span>
            <span className={styles.migrationRunTarget}>
              {run.options.targetSqlitePath || run.options.targetDatabaseUrlMasked}
            </span>
          </div>
          <div className={styles.migrationRunActions}>
            {active ? (
              <span className={styles.migrationLive}>
                <span className={styles.migrationLiveDot} />
                {ct("后台运行中")}
              </span>
            ) : null}
            {elapsed ? (
              <span className={styles.migrationMuted}>
                {ct("耗时 {duration}", { duration: elapsed })}
              </span>
            ) : null}
            {active ? (
              <Button
                size="sm"
                variant="ghost"
                data-testid={mode === "forward"
                  ? "storage-coordinator-cancel" : "storage-rollback-cancel"}
                loading={cancelMigrationRun.isPending}
                onClick={onCancel}
              >
                {ct("取消任务")}
              </Button>
            ) : null}
          </div>
        </div>

        <div className={styles.migrationProgressHero}>
          <div className={styles.migrationProgressMeta}>
            <span>
              {activeStep
                ? ct("当前步骤：{step}", { step: ct(activeStep) })
                : run.status === "done"
                  ? ct("全部步骤已完成")
                  : run.status === "failed"
                    ? ct("任务在失败步骤处中止")
                    : ct("任务已结束")}
            </span>
            <span className={styles.migrationPercent}>{percent}%</span>
          </div>
          <div
            className={`${styles.migrationBar} ${
              active ? styles.migrationBarActive : ""
            }`}
            role="progressbar"
            aria-label={ct("迁移进度")}
            aria-valuemin={0}
            aria-valuemax={100}
            aria-valuenow={percent}
          >
            <span style={{ width: `${percent}%` }} />
          </div>
        </div>

        {active ? (
          <div className={styles.migrationBackgroundHint}>
            {ct("任务在后台持续执行，可切换到其他页面；返回本页会自动恢复进度。")}
          </div>
        ) : null}

        {run.status === "done" ? (
          <div
            className={`${styles.migrationResultBanner} ${styles.migrationResultSuccess}`}
            data-testid={mode === "forward"
              ? "storage-coordinator-success" : "storage-rollback-success"}
          >
            <span className={styles.migrationResultIcon}>✓</span>
            <div className={styles.migrationResultBody}>
              <b>{completionTitle}</b>
              <p>{completionText}</p>
              {metrics.length > 0 ? (
                <div className={styles.migrationMetrics}>
                  {metrics.map((item) => (
                    <span key={item.label} className={styles.migrationMetric}>
                      <span>{item.label}</span>
                      <b>{item.value}</b>
                    </span>
                  ))}
                </div>
              ) : null}
            </div>
          </div>
        ) : null}

        {run.status === "failed" ? (
          <div
            className={`${styles.migrationResultBanner} ${styles.migrationResultFailed}`}
            data-testid={mode === "forward"
              ? "storage-coordinator-failure" : "storage-rollback-failure"}
          >
            <span className={styles.migrationResultIcon}>!</span>
            <div className={styles.migrationResultBody}>
              <b>{mode === "forward" ? ct("完整热迁移失败") : ct("回滚失败")}</b>
              <p>{run.error || ct("未知错误")}</p>
            </div>
          </div>
        ) : null}

        {run.status === "cancelled" ? (
          <div className={`${styles.migrationResultBanner} ${styles.migrationResultNeutral}`}>
            <span className={styles.migrationResultIcon}>i</span>
            <div className={styles.migrationResultBody}>
              <b>{ct("任务已取消")}</b>
              <p>{ct("已完成的步骤不会回退；如需继续请重新发起任务。")}</p>
            </div>
          </div>
        ) : null}

        <div className={styles.migrationTimeline}>
          {run.steps.map((step) => {
            const stepPercent = Math.round(
              Math.max(0, Math.min(100, (step.progress || 0) * 100)),
            );
            const running = step.status === "running";
            return (
              <div
                key={step.stepKey}
                className={`${styles.migrationStep} ${
                  running ? styles.migrationStepActive : ""
                } ${
                  step.status === "failed" ? styles.migrationStepFailed : ""
                }`}
                data-testid={mode === "forward"
                  ? `storage-coordinator-step-${step.stepKey}`
                  : `storage-rollback-step-${step.stepKey}`}
              >
                <span className={`${styles.migrationStepDot} ${
                  migrationStepDotTone(step.status)
                }`}>
                  {step.status === "done" || step.status === "skipped"
                    ? "✓"
                    : step.status === "failed"
                      ? "!"
                      : step.seq}
                </span>
                <div className={styles.migrationStepBody}>
                  <div className={styles.migrationStepTop}>
                    <span className={styles.migrationStepTitle}>
                      {step.seq}. {ct(step.title)}
                    </span>
                    <span className={`${styles.badge} ${migrationStepTone(step.status)}`}>
                      {migrationStepStatusLabel(step.status)}
                    </span>
                    {running ? (
                      <span className={styles.migrationStepPercent}>
                        {stepPercent}%
                      </span>
                    ) : null}
                  </div>
                  {running ? (
                    <div className={styles.migrationStepBar}>
                      <span style={{ width: `${stepPercent}%` }} />
                    </div>
                  ) : null}
                  {step.message ? (
                    <span className={styles.migrationStepMessage}>
                      {step.message}
                    </span>
                  ) : null}
                </div>
              </div>
            );
          })}
        </div>
      </div>
    );
  }

  return (
    <div className={styles.migrationStack}>
      <section
        className={styles.migrationPanel}
        data-testid="storage-runtime-database-panel"
      >
        <div className={styles.storageTypesHead}>
          <h2>{ct("当前运行环境")}</h2>
          <p>{ct("这里只读展示当前运行的数据库和默认文件存储；数据库连接配置请前往「数据配置」，文件存储配置请前往「支持存储类型」。")}</p>
        </div>
        <div className={styles.runtimeSummary}>
          <div className={styles.runtimeSummaryItem}>
            <span>{ct("当前运行数据库")}</span>
            <b>{database?.driver === "postgresql" ? "PostgreSQL" : "SQLite"}</b>
          </div>
          <div className={styles.runtimeSummaryItem}>
            <span>{ct("当前默认存储")}</span>
            <b>
              {defaultBackend
                ? `${defaultBackend.name} · ${defaultBackend.kind === "s3" ? "S3" : ct("本地目录")}`
                : ct("未配置")}
            </b>
          </div>
        </div>
      </section>

      <div className={styles.migrationSubTabsCard}>
        <Tabs
          ariaLabel={ct("迁移与回滚")}
          value={sub}
          onChange={onSubChange}
          items={[
            { key: "files", label: ct("文件迁移"), testId: "storage-migration-tab-files" },
            { key: "full", label: ct("完整热迁移"), testId: "storage-migration-tab-full" },
            { key: "rollback", label: ct("回滚到 SQLite"), testId: "storage-migration-tab-rollback" },
            { key: "trash", label: ct("删除对象回收区"), testId: "storage-migration-tab-trash" },
          ]}
        />
      </div>

      {sub === "files" ? (
        <section
          className={styles.migrationPanel}
          data-testid="storage-migration-panel"
        >
          <div className={styles.storageTypesHead}>
            <h2>{ct("文件迁移")}</h2>
            <p>{ct("将本地附件、导出、插件和工作区文件增量迁移到当前默认的 S3 兼容存储，或从对象存储迁回本地。")}</p>
          </div>
          <div
            className={`${styles.alert} ${styles.alertInfo}`}
            data-testid="storage-migration-boundary-note"
          >
            {ct("迁移范围仅包含附件、导出文件、插件包和工作区文件；data/backups 备份目录、storage-cache 缓存和 storage-trash 回收区不在此次迁移中。")}
          </div>
          <div className={styles.migrationGrid}>
            <label className={styles.field}>
              <span>{ct("迁移方向")}</span>
              <select
                data-testid="storage-migration-direction"
                value={fileDirection}
                disabled={migrationRunning}
                onChange={(event) => setFileDirection(
                  normalizeDirection(event.target.value),
                )}
              >
                <option
                  value="local_to_s3"
                  disabled={currentStorageKind === "s3" || !hasActiveS3Backend}
                >
                  {ct("本地 → 对象存储")}
                </option>
                <option
                  value="s3_to_local"
                  disabled={currentStorageKind !== "s3"}
                >
                  {ct("对象存储 → 本地")}
                </option>
              </select>
              <p className={styles.hint}>
                {ct("本地 → 对象存储：上传到当前默认的 MinIO/S3；对象存储 → 本地：下载回本地目录。")}
              </p>
              {fileDirectionUnavailable ? (
                <p className={styles.migrationWarning}>
                  {fileDirectionUnavailableReason}
                </p>
              ) : null}
            </label>
            <div className={styles.field}>
              <span>{ct("文件类别")}</span>
              <div className={styles.migrationChecks}>
                {STORAGE_MIGRATION_CATEGORIES.map((item) => (
                  <label key={item.key} className={styles.migrationCheck}>
                    <input
                      type="checkbox"
                      data-testid={`storage-migration-category-${item.key}`}
                      checked={fileCategories.includes(item.key)}
                      disabled={migrationRunning}
                      onChange={() => setFileCategories((current) => (
                        toggleCategoryIn(current, item.key)
                      ))}
                    />
                    <span>{ct(item.label)}</span>
                  </label>
                ))}
              </div>
              <p className={styles.hint}>
                {ct("只处理勾选的类别；至少保留一个类别。")}
              </p>
            </div>
          </div>
          <div className={styles.migrationOptionList}>
            <label className={styles.migrationOption}>
              <input
                type="checkbox"
                data-testid="storage-migration-delete"
                checked={fileDelete}
                disabled={migrationRunning}
                onChange={(event) => setFileDelete(event.target.checked)}
              />
              <span>
                <b>{ct("同步删除目标端多余文件")}</b>
                <small>{ct("源端不存在的文件会从目标端移入删除对象回收区，不会物理删除。")}</small>
              </span>
            </label>
            <label className={styles.migrationOption}>
              <input
                type="checkbox"
                data-testid="storage-migration-dry-run"
                checked={fileDryRun}
                disabled={migrationRunning}
                onChange={(event) => setFileDryRun(event.target.checked)}
              />
              <span>
                <b>{ct("仅预演，不写入或删除任何文件")}</b>
                <small>{ct("只扫描并统计计划复制/删除的数量，不修改目标存储。")}</small>
              </span>
            </label>
          </div>
          <div className={styles.migrationActions}>
            <span className={styles.migrationHint}>
              {ct("迁移使用当前默认的 S3 兼容存储；不会自动切换默认存储。")}
            </span>
            <span className={styles.spacer} />
            <Button
              size="sm"
              data-testid="storage-migration-start"
              loading={startMigration.isPending}
              disabled={migrationRunning || fileDirectionUnavailable}
              onClick={() => void startFileMigration()}
            >
              {ct("开始迁移")}
            </Button>
          </div>
          {currentJob ? (
            <div
              className={styles.migrationStatus}
              data-testid="storage-migration-status"
            >
              <div className={styles.migrationStatusHead}>
                <b>{ct("最近任务")}</b>
                <span className={`${styles.badge} ${migrationTone(currentJob.status)}`}>
                  {migrationStatusLabel(currentJob.status)}
                </span>
                <span className={styles.migrationMuted}>
                  {currentJob.direction === "local_to_s3"
                    ? ct("本地 → 对象存储")
                    : ct("对象存储 → 本地")}
                  {currentJob.dryRun ? ` · ${ct("预演")}` : ""}
                </span>
                <span className={styles.spacer} />
                {migrationRunning ? (
                  <Button
                    size="sm"
                    variant="ghost"
                    data-testid="storage-migration-cancel"
                    loading={cancelMigration.isPending}
                    onClick={() => void cancelFileMigration()}
                  >
                    {ct("取消任务")}
                  </Button>
                ) : null}
              </div>
              <div className={styles.migrationProgressHero}>
                <div className={styles.migrationProgressMeta}>
                  <span>
                    {migrationRunning
                      ? ct("正在执行文件迁移")
                      : currentJob.status === "done"
                        ? ct("文件迁移已完成")
                        : ct("任务已结束")}
                  </span>
                  <span className={styles.migrationPercent}>
                    {Math.round(progressPercent)}%
                  </span>
                </div>
                <div
                  className={`${styles.migrationBar} ${
                    migrationRunning ? styles.migrationBarActive : ""
                  }`}
                  role="progressbar"
                  aria-label={ct("迁移进度")}
                  aria-valuemin={0}
                  aria-valuemax={100}
                  aria-valuenow={progressPercent}
                >
                  <span style={{ width: `${progressPercent}%` }} />
                </div>
              </div>
              {migrationRunning ? (
                <div className={styles.migrationBackgroundHint}>
                  {ct("任务在后台持续执行，可切换到其他页面；返回本页会自动恢复进度。")}
                </div>
              ) : null}
              {migrationRunning ? (
                <p className={styles.migrationMuted}>
                  {currentJob.progress && currentJob.progress.total > 0
                    ? ct("正在处理 {category}：{index}/{total} · {key}", {
                      category: migrationCategoryLabel(currentJob.progress.category),
                      index: currentJob.progress.index,
                      total: currentJob.progress.total,
                      key: currentJob.progress.key,
                    })
                    : ct("正在扫描文件…")}
                </p>
              ) : null}
              {currentJob.status === "failed" && currentJob.error ? (
                <div className={`${styles.migrationResultBanner} ${styles.migrationResultFailed}`}>
                  <span className={styles.migrationResultIcon}>!</span>
                  <div className={styles.migrationResultBody}>
                    <b>{ct("文件迁移失败")}</b>
                    <p>{currentJob.error}</p>
                  </div>
                </div>
              ) : null}
              {currentJob.status === "done" && currentSummary?.ok ? (
                <div className={`${styles.migrationResultBanner} ${styles.migrationResultSuccess}`}>
                  <span className={styles.migrationResultIcon}>✓</span>
                  <div className={styles.migrationResultBody}>
                    <b>{ct("文件迁移并校验完成")}</b>
                    <p>{ct("各文件类别的数量与哈希校验均已通过。")}</p>
                  </div>
                </div>
              ) : null}
              {currentSummary ? (
                <div className={styles.migrationSummary}>
                  <p>
                    {currentSummary.ok
                      ? ct("分类结果")
                      : ct("迁移未通过校验")}
                  </p>
                  <div className={styles.migrationCategories}>
                    {STORAGE_MIGRATION_CATEGORIES.map((item) => {
                      const info = currentSummary.categories[item.key];
                      if (!info) return null;
                      const diffCount = info.missing.length
                        + info.extra.length + info.changed.length;
                      return (
                        <div key={item.key} className={styles.migrationCategoryRow}>
                          <b>{ct(item.label)}</b>
                          <span>
                            {ct("复制 {copied} · 跳过 {skipped} · 删除 {deleted} · 失败 {failed}", {
                              copied: info.copied,
                              skipped: info.skipped,
                              deleted: info.deleted,
                              failed: info.failed,
                            })}
                          </span>
                          <span>
                            {info.verified ? ct("校验通过") : ct("校验失败")}
                          </span>
                          {diffCount > 0 ? (
                            <span>
                              {ct("差异：缺失 {missing} · 多余 {extra} · 不一致 {changed}", {
                                missing: info.missing.length,
                                extra: info.extra.length,
                                changed: info.changed.length,
                              })}
                            </span>
                          ) : null}
                        </div>
                      );
                    })}
                  </div>
                </div>
              ) : null}
            </div>
          ) : null}
        </section>
      ) : null}

      {sub === "full" ? (
        <section
          className={styles.migrationPanel}
          data-testid="storage-coordinator-panel"
        >
          <div className={styles.storageTypesHead}>
            <h2>{ct("完整热迁移")}</h2>
            <p>{ct("按步骤执行数据库前向迁移、最终写屏障、文件 outbox 追平、文件/引用校验与原子配置切换。")}</p>
          </div>
          <div className={`${styles.alert} ${styles.alertInfo}`}>
            {ct("完整热迁移会同步数据库和所选类别文件；data/backups 备份目录不包含在内，请单独执行备份或配置异地备份。")}
          </div>
          {runtimeIsPostgres ? (
            <div
              className={`${styles.alert} ${styles.alertWarn}`}
              data-testid="storage-coordinator-already-postgresql"
            >
              {ct("当前已运行 PostgreSQL，无法再次从 SQLite 执行完整热迁移；如需重新迁移，请先回滚到 SQLite。")}
            </div>
          ) : null}
          <label className={styles.field}>
            <span>{ct("目标 PostgreSQL 连接串")}</span>
            <input
              data-testid="storage-coordinator-target"
              type="password"
              autoComplete="new-password"
              value={forwardTargetUrl}
              disabled={runActive || runtimeIsPostgres}
              placeholder={database?.postgresConfigured
                ? ct("已保存：{url}（留空沿用）", {
                  url: database.postgresUrlMasked || "postgresql://***",
                })
                : "postgresql://user:pass@127.0.0.1:5432/polyopus"}
              onChange={(event) => setForwardTargetUrl(event.target.value)}
            />
            <p className={styles.hint}>
              {ct("连接串已加密保存并脱敏显示；留空使用「数据配置」中已保存的连接串，填写新值则覆盖本次目标。")}
            </p>
          </label>
          {database && !database.postgresConfigured ? (
            <span className={styles.migrationHint}>
              {ct("当前配置中未发现 PostgreSQL 连接串，请先配置或手动填写目标连接串。")}
            </span>
          ) : null}
          <div className={styles.migrationGrid}>
            <label className={styles.field}>
              <span>{ct("文件迁移方向")}</span>
              <select
                data-testid="storage-coordinator-direction"
                value={forwardDirection}
                disabled={runActive || runtimeIsPostgres}
                onChange={(event) => setForwardDirection(
                  normalizeDirection(event.target.value),
                )}
              >
                <option value="local_to_s3">{ct("本地 → 对象存储")}</option>
                <option value="s3_to_local">{ct("对象存储 → 本地")}</option>
              </select>
              <p className={styles.hint}>
                {ct("完整热迁移同时迁移数据库和所选类别的文件。")}
              </p>
            </label>
            <div className={styles.field}>
              <span>{ct("文件类别")}</span>
              <div className={styles.migrationChecks}>
                {STORAGE_MIGRATION_CATEGORIES.map((item) => (
                  <label key={item.key} className={styles.migrationCheck}>
                    <input
                      type="checkbox"
                      data-testid={`storage-coordinator-category-${item.key}`}
                      checked={forwardCategories.includes(item.key)}
                      disabled={runActive || runtimeIsPostgres}
                      onChange={() => setForwardCategories((current) => (
                        toggleCategoryIn(current, item.key)
                      ))}
                    />
                    <span>{ct(item.label)}</span>
                  </label>
                ))}
              </div>
              <p className={styles.hint}>
                {ct("至少保留一个类别；默认与最近一次完整迁移一致。")}
              </p>
            </div>
          </div>
          <div className={styles.migrationOptionList}>
            <label className={styles.migrationOption}>
              <input
                type="checkbox"
                data-testid="storage-coordinator-apply-switch"
                checked={forwardApplySwitch}
                disabled={runActive || runtimeIsPostgres}
                onChange={(event) => setForwardApplySwitch(event.target.checked)}
              />
              <span>
                <b>{ct("迁移校验通过后自动切换运行配置")}</b>
                <small>{ct("勾选后会把 config.json 切换到目标 PostgreSQL；不勾选只执行迁移与校验。切换后需重启服务生效。")}</small>
              </span>
            </label>
            <label className={styles.migrationOption}>
              <input
                type="checkbox"
                data-testid="storage-coordinator-delete"
                checked={forwardDelete}
                disabled={runActive || runtimeIsPostgres}
                onChange={(event) => setForwardDelete(event.target.checked)}
              />
              <span>
                <b>{ct("同步删除目标端多余文件")}</b>
                <small>{ct("源端不存在的文件会从目标端移入删除对象回收区，不会物理删除。")}</small>
              </span>
            </label>
          </div>
          <div className={styles.migrationActions}>
            <span className={styles.migrationHint}>
              {ct("完整迁移会在最终写屏障内追平数据库与文件；文件选项使用本页勾选的配置。")}
            </span>
            <span className={styles.spacer} />
            <Button
              size="sm"
              data-testid="storage-coordinator-start"
              loading={startMigrationRun.isPending}
              disabled={runActive || runtimeIsPostgres}
              onClick={() => void startForwardMigration()}
            >
              {ct("开始完整迁移")}
            </Button>
          </div>
          {currentRun ? renderRunStatus(currentRun, "forward") : null}
        </section>
      ) : null}

      {sub === "rollback" ? (
        <section
          className={styles.migrationPanel}
          data-testid="storage-rollback-panel"
        >
          <div className={styles.storageTypesHead}>
            <h2>{ct("回滚到 SQLite + 本地目录")}</h2>
            <p>{ct("在写屏障内从 PostgreSQL 与对象存储反向迁移到 SQLite 和本地默认目录，校验通过后备份旧 SQLite 并切回配置。")}</p>
          </div>
          <div className={`${styles.alert} ${styles.alertInfo}`}>
            {ct("回滚会恢复数据库、所选文件类别和配置；data/backups 备份目录与缓存不在回滚范围内。")}
          </div>
          <label className={styles.field}>
            <span>{ct("SQLite 回滚目标（默认固定路径，不支持调整）")}</span>
            <input
              data-testid="storage-rollback-target"
              value={rollbackTargetValue}
              placeholder="data/polyopus.db"
              readOnly
            />
            <p className={styles.hint}>
              {ct("SQLite 是默认单机数据库且仅作为回滚目标；回滚前会备份已有 SQLite 文件。")}
            </p>
          </label>
          <div className={styles.field}>
            <span>{ct("回滚文件类别")}</span>
            <div className={styles.migrationChecks}>
              {STORAGE_MIGRATION_CATEGORIES.map((item) => (
                <label key={item.key} className={styles.migrationCheck}>
                  <input
                    type="checkbox"
                    data-testid={`storage-rollback-category-${item.key}`}
                    checked={rollbackCategories.includes(item.key)}
                    disabled={rollbackActive}
                    onChange={() => setRollbackCategories((current) => (
                      toggleCategoryIn(current, item.key)
                    ))}
                  />
                  <span>{ct(item.label)}</span>
                </label>
              ))}
            </div>
            <p className={styles.hint}>
              {ct("回滚方向固定为对象存储 → 本地；只处理勾选的类别，至少保留一个。")}
            </p>
          </div>
          <div className={styles.migrationOptionList}>
            <label className={styles.migrationOption}>
              <input
                type="checkbox"
                data-testid="storage-rollback-apply-switch"
                checked={rollbackApplySwitch}
                disabled={rollbackActive}
                onChange={(event) => setRollbackApplySwitch(event.target.checked)}
              />
              <span>
                <b>{ct("校验通过后自动切换运行配置到 SQLite")}</b>
                <small>{ct("勾选后会把 config.json 切换回 SQLite；不勾选只执行回滚与校验。切换后需重启服务生效。")}</small>
              </span>
            </label>
          </div>
          <div className={styles.migrationHint}>
            {ct("回滚会先暂停写入并等待 worker 排空；旧 SQLite 会保留为备份。")}
            {" "}
            {ct("本地存在但对象存储中不存在的文件会移入删除对象回收区，不会物理删除。")}
          </div>
          <div className={styles.migrationActions}>
            <span className={styles.migrationHint}>
              {ct("回滚方向固定为对象存储 → 本地；文件类别使用本页勾选的配置。")}
            </span>
            <span className={styles.spacer} />
            <Button
              size="sm"
              data-testid="storage-rollback-start"
              loading={startRollback.isPending}
              disabled={rollbackActive}
              onClick={() => void startRollbackMigration()}
            >
              {ct("开始回滚")}
            </Button>
          </div>
          {currentRollback ? renderRunStatus(currentRollback, "rollback") : null}
        </section>
      ) : null}

      {sub === "trash" ? (
        <section
          className={styles.migrationPanel}
          data-testid="storage-trash-panel"
        >
          <div className={styles.storageTypesHead}>
            <h2>{ct("删除对象回收区")}</h2>
            <p>{ct("迁移删除传播与 outbox 删除会先移入回收区；可恢复或永久清理。")}</p>
            <span className={styles.spacer} />
            <Button
              size="sm"
              variant="outline"
              onClick={() => void trashQuery.refetch()}
            >
              {ct("刷新")}
            </Button>
            {trashRows.length > 0 ? (
              <Button
                size="sm"
                variant="ghost"
                className={styles.danger}
                data-testid="storage-trash-purge-all"
                loading={purgeAllTrash.isPending}
                disabled={filteredTrashRows.length === 0}
                onClick={askPurgeFilteredTrash}
              >
                {trashCategory !== "all" || trashSearch.trim()
                  ? ct("一键清理筛选结果（{count}）", {
                    count: filteredTrashRows.length,
                  })
                  : ct("一键清理全部（{count}）", {
                    count: trashRows.length,
                  })}
              </Button>
            ) : null}
          </div>
          {trashQuery.isLoading ? (
            <p className={styles.migrationMuted}>{ct("加载回收区…")}</p>
          ) : trashQuery.isError ? (
            <p className={styles.migrationError}>{ct("回收区加载失败")}</p>
          ) : trashRows.length === 0 ? (
            <div className={styles.trashEmpty}>
              <b>{ct("回收区为空")}</b>
              <p>{ct("迁移删除传播与 outbox 删除的对象会出现在这里。")}</p>
            </div>
          ) : (
            <>
              <div className={styles.trashSummary}>
                <div className={styles.trashSummaryCard}>
                  <span>{ct("待处理对象")}</span>
                  <b>{trashRows.length}</b>
                </div>
                <div className={styles.trashSummaryCard}>
                  <span>{ct("占用空间")}</span>
                  <b>{bytes(trashTotalSize)}</b>
                </div>
                {STORAGE_MIGRATION_CATEGORIES.map((item) => (
                  <button
                    key={item.key}
                    type="button"
                    className={`${styles.trashSummaryChip} ${
                      trashCategory === item.key ? styles.trashSummaryChipActive : ""
                    }`}
                    onClick={() => setTrashCategory(
                      trashCategory === item.key ? "all" : item.key,
                    )}
                  >
                    <span>{ct(item.label)}</span>
                    <b>{trashCategoryCounts[item.key]}</b>
                  </button>
                ))}
              </div>

              <div className={styles.trashToolbar}>
                <input
                  data-testid="storage-trash-search"
                  type="search"
                  value={trashSearch}
                  placeholder={ct("搜索文件路径、回收编号或原因…")}
                  onChange={(event) => setTrashSearch(event.target.value)}
                />
                <select
                  data-testid="storage-trash-category"
                  value={trashCategory}
                  onChange={(event) => setTrashCategory(
                    event.target.value as "all" | StorageMigrationCategory,
                  )}
                >
                  <option value="all">{ct("全部类别")}</option>
                  {STORAGE_MIGRATION_CATEGORIES.map((item) => (
                    <option key={item.key} value={item.key}>
                      {ct(item.label)}
                    </option>
                  ))}
                </select>
                <span className={styles.migrationMuted}>
                  {ct("共 {count} 条", { count: filteredTrashRows.length })}
                </span>
                {trashCategory !== "all" || trashSearch.trim() ? (
                  <Button
                    size="sm"
                    variant="ghost"
                    onClick={() => {
                      setTrashCategory("all");
                      setTrashSearch("");
                    }}
                  >
                    {ct("清除筛选")}
                  </Button>
                ) : null}
              </div>

              {filteredTrashRows.length === 0 ? (
                <div className={styles.trashEmpty}>
                  <b>{ct("没有匹配的回收区对象")}</b>
                  <p>{ct("调整搜索条件或类别筛选后再试。")}</p>
                </div>
              ) : (
                <>
                  <div className={styles.trashTable}>
                    <div className={styles.trashTableHead}>
                      <span>{ct("文件路径")}</span>
                      <span>{ct("类别")}</span>
                      <span>{ct("大小")}</span>
                      <span>{ct("位置")}</span>
                      <span>{ct("移入时间")}</span>
                      <span>{ct("操作")}</span>
                    </div>
                    {pagedTrashRows.map((row) => (
                      <div
                        key={row.trashId}
                        className={styles.trashRow}
                        data-testid="storage-trash-row"
                      >
                        <div className={styles.trashKeyCell}>
                          <span className={styles.trashKey} title={row.key}>
                            {row.key}
                          </span>
                          <span className={styles.trashKeyMeta}>
                            {row.reason || row.trashId}
                          </span>
                        </div>
                        <span className={`${styles.badge} ${styles.badgeNeutral}`}>
                          {migrationCategoryLabel(row.category)}
                        </span>
                        <span className={styles.trashSize}>{bytes(row.size)}</span>
                        <span className={styles.migrationMuted}>
                          {row.storeKind === "s3" ? ct("对象存储") : ct("本地")}
                        </span>
                        <span className={styles.trashTime}>
                          {formatClock(row.createdAt)}
                        </span>
                        <div className={styles.trashActions}>
                          <Button
                            size="sm"
                            variant="outline"
                            data-testid="storage-trash-restore"
                            loading={restoreTrash.isPending}
                            onClick={() => void restoreTrashItem(row)}
                          >
                            {ct("恢复")}
                          </Button>
                          <Button
                            size="sm"
                            variant="ghost"
                            className={styles.danger}
                            data-testid="storage-trash-purge"
                            loading={purgeTrash.isPending}
                            onClick={() => setPurgeRowTarget(row)}
                          >
                            {ct("永久清理")}
                          </Button>
                        </div>
                      </div>
                    ))}
                  </div>
                  <div className={styles.trashPager}>
                    <span className={styles.migrationMuted}>
                      {ct("第 {page} / {pages} 页", {
                        page: safeTrashPage,
                        pages: trashTotalPages,
                      })}
                    </span>
                    <span className={styles.spacer} />
                    <Button
                      size="sm"
                      variant="outline"
                      disabled={safeTrashPage <= 1}
                      onClick={() => setTrashPage((page) => Math.max(1, page - 1))}
                    >
                      {ct("上一页")}
                    </Button>
                    <Button
                      size="sm"
                      variant="outline"
                      disabled={safeTrashPage >= trashTotalPages}
                      onClick={() => setTrashPage((page) => (
                        Math.min(trashTotalPages, page + 1)
                      ))}
                    >
                      {ct("下一页")}
                    </Button>
                  </div>
                </>
              )}
            </>
          )}
        </section>
      ) : null}

      <Dialog
        open={purgeRowTarget !== null}
        onOpenChange={(open) => {
          if (!open) setPurgeRowTarget(null);
        }}
        title={ct("永久清理回收区对象")}
        width={430}
        footerVariant="plain"
        footer={(
          <>
            <Button
              size="sm"
              variant="secondary"
              onClick={() => setPurgeRowTarget(null)}
            >
              {ct("取消")}
            </Button>
            <Button
              size="sm"
              variant="danger"
              loading={purgeTrash.isPending}
              onClick={() => void purgeTrashItem()}
            >
              {ct("永久清理")}
            </Button>
          </>
        )}
      >
        <div className={styles.unsavedPrompt}>
          <span className={styles.unsavedPromptIcon}>!</span>
          <div className={styles.unsavedPromptBody}>
            <b>
              {ct("确定永久删除回收区文件 {key}？", {
                key: purgeRowTarget?.key ?? "",
              })}
            </b>
            <p>{ct("此操作不可恢复。")}</p>
          </div>
        </div>
      </Dialog>

      <Dialog
        open={purgeFilteredOpen}
        onOpenChange={(open) => {
          if (!open) setPurgeFilteredOpen(false);
        }}
        title={ct("一键清理回收区对象")}
        width={430}
        footerVariant="plain"
        footer={(
          <>
            <Button
              size="sm"
              variant="secondary"
              onClick={() => setPurgeFilteredOpen(false)}
            >
              {ct("取消")}
            </Button>
            <Button
              size="sm"
              variant="danger"
              loading={purgeAllTrash.isPending}
              onClick={() => void purgeFilteredTrash()}
            >
              {ct("永久清理")}
            </Button>
          </>
        )}
      >
        <div className={styles.unsavedPrompt}>
          <span className={styles.unsavedPromptIcon}>!</span>
          <div className={styles.unsavedPromptBody}>
            <b>
              {ct("确定永久清理当前筛选的 {count} 个回收区对象（{size}）？此操作不可恢复。", {
                count: filteredTrashRows.length,
                size: bytes(filteredTrashRows.reduce(
                  (total, row) => total + Math.max(0, row.size || 0), 0,
                )),
              })}
            </b>
          </div>
        </div>
      </Dialog>
    </div>
  );
}
