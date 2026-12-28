/** Admin storage migrations: file sync, full hot migration, rollback, recycle area. */

import { useEffect, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { Button, Tabs } from "@/components/ui";
import {
  useAdminApp,
  useCancelStorageMigration,
  useCancelStorageMigrationRun,
  usePurgeStorageTrash,
  useRestoreStorageTrash,
  useSaveAppConfig,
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
  StorageTrashRow,
} from "@/lib/api/wire";
import { adminOpsText, useAdminOpsT } from "@/lib/adminOpsI18n";
import styles from "./AdminConfig.module.css";

type MigrationSubTab = "files" | "full" | "rollback" | "trash";

const STORAGE_MIGRATION_CATEGORIES: Array<{
  key: StorageMigrationCategory;
  label: string;
}> = [
  { key: "attachments", label: "附件" },
  { key: "exports", label: "导出文件" },
  { key: "plugins", label: "插件包与 UI" },
  { key: "workspace", label: "工作区文件" },
];

function bytes(value: number): string {
  if (value < 1024) return `${value} B`;
  if (value < 1024 ** 2) return `${(value / 1024).toFixed(1)} KB`;
  if (value < 1024 ** 3) return `${(value / 1024 ** 2).toFixed(1)} MB`;
  return `${(value / 1024 ** 3).toFixed(2)} GB`;
}

function messageOf(error: unknown): string {
  return error instanceof Error ? error.message : adminOpsText("操作失败");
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
  onNotice,
  onError,
}: {
  snapshot?: StorageSnapshot;
  onNotice: (message: string) => void;
  onError: (message: string) => void;
}) {
  const ct = useAdminOpsT();
  const queryClient = useQueryClient();
  const appQuery = useAdminApp();
  const saveAppConfig = useSaveAppConfig();
  const rawConfig = appQuery.data?.config.raw;
  const migrations = useStorageMigrations();
  const startMigration = useStartStorageMigration();
  const cancelMigration = useCancelStorageMigration();
  const migrationRuns = useStorageMigrationRuns();
  const startMigrationRun = useStartStorageMigrationRun();
  const cancelMigrationRun = useCancelStorageMigrationRun();
  const startRollback = useStartStorageRollback();
  const trashQuery = useStorageTrash();
  const restoreTrash = useRestoreStorageTrash();
  const purgeTrash = usePurgeStorageTrash();

  const [sub, setSub] = useState<MigrationSubTab>("files");
  const [dbDriver, setDbDriver] = useState("sqlite");
  const [dbSqlitePath, setDbSqlitePath] = useState("");
  const [dbPostgresUrl, setDbPostgresUrl] = useState("");
  const [dbDraftReady, setDbDraftReady] = useState(false);
  const [migrationDirection, setMigrationDirection] = useState<StorageMigrationDirection>(
    "local_to_s3",
  );
  const [migrationCategories, setMigrationCategories] = useState<
    StorageMigrationCategory[]
  >(() => STORAGE_MIGRATION_CATEGORIES.map((item) => item.key));
  const [migrationDelete, setMigrationDelete] = useState(false);
  const [migrationDryRun, setMigrationDryRun] = useState(false);
  const [activeJobId, setActiveJobId] = useState<string | null>(null);
  const [targetDatabaseUrl, setTargetDatabaseUrl] = useState("");
  const [targetUrlInitialized, setTargetUrlInitialized] = useState(false);
  const [applySwitch, setApplySwitch] = useState(false);
  const [activeRunId, setActiveRunId] = useState<string | null>(null);
  const [targetSqlitePath, setTargetSqlitePath] = useState("");
  const [rollbackApplySwitch, setRollbackApplySwitch] = useState(true);
  const [activeRollbackRunId, setActiveRollbackRunId] = useState<string | null>(
    null,
  );

  const latestJob = migrations.data?.items[0] ?? null;
  const observedJobId = activeJobId ?? latestJob?.jobId ?? null;
  const migrationQuery = useStorageMigration(observedJobId);
  const currentJob = migrationQuery.data
    ?? migrations.data?.items.find((job) => job.jobId === observedJobId)
    ?? latestJob;
  const migrationRunning = currentJob?.status === "pending"
    || currentJob?.status === "running";
  const currentSummary = currentJob?.summary ?? null;
  const progressPercent = Math.max(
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
  const rollbackTargetDefault = database?.sqlitePath || snapshot?.db.path || "";
  const rollbackTargetValue = targetSqlitePath || rollbackTargetDefault;

  useEffect(() => {
    if (targetUrlInitialized || !database) return;
    setTargetDatabaseUrl(database.postgresUrl || "");
    setTargetUrlInitialized(true);
  }, [database, targetUrlInitialized]);

  useEffect(() => {
    if (dbDraftReady || !rawConfig) return;
    const cfg = rawConfig.database;
    setDbDriver(String(cfg?.driver || "sqlite"));
    setDbSqlitePath(String(cfg?.sqlite_path || ""));
    setDbPostgresUrl(String(cfg?.url || ""));
    setDbDraftReady(true);
  }, [rawConfig, dbDraftReady]);

  function migrationCategoryLabel(key: StorageMigrationCategory): string {
    const item = STORAGE_MIGRATION_CATEGORIES.find((entry) => entry.key === key);
    return item ? ct(item.label) : key;
  }

  function toggleMigrationCategory(key: StorageMigrationCategory) {
    setMigrationCategories((current) => (
      current.includes(key)
        ? current.filter((item) => item !== key)
        : STORAGE_MIGRATION_CATEGORIES
          .map((item) => item.key)
          .filter((item) => item === key || current.includes(item))
    ));
  }

  async function startFileMigration() {
    if (migrationCategories.length === 0) {
      onError(ct("请至少选择一个文件类别"));
      return;
    }
    try {
      const job = await startMigration.mutateAsync({
        direction: migrationDirection,
        categories: migrationCategories,
        delete: migrationDelete,
        dryRun: migrationDryRun,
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
    if (!targetDatabaseUrl.trim()) {
      onError(ct("请填写目标 PostgreSQL 连接串"));
      return;
    }
    if (migrationCategories.length === 0) {
      onError(ct("请至少选择一个文件类别"));
      return;
    }
    try {
      const run = await startMigrationRun.mutateAsync({
        targetDatabaseUrl: targetDatabaseUrl.trim() || undefined,
        applySwitch,
        fileDirection: migrationDirection,
        categories: migrationCategories,
        delete: migrationDelete,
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
    if (migrationCategories.length === 0) {
      onError(ct("请至少选择一个文件类别"));
      return;
    }
    try {
      const run = await startRollback.mutateAsync({
        targetSqlitePath: targetSqlitePath.trim()
          || rollbackTargetDefault || undefined,
        applySwitch: rollbackApplySwitch,
        categories: migrationCategories,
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

  async function purgeTrashItem(row: StorageTrashRow) {
    if (!window.confirm(ct("确定永久删除回收区文件 {key}？", {
      key: row.key,
    }))) {
      return;
    }
    try {
      await purgeTrash.mutateAsync(row.trashId);
      onNotice(ct("已永久清理回收区文件 {key}", { key: row.key }));
    } catch (error) {
      onError(messageOf(error));
    }
  }

  async function saveDatabaseConfig() {
    if (!rawConfig) return;
    try {
      await saveAppConfig.mutateAsync({
        ...rawConfig,
        database: {
          driver: dbDriver,
          sqlite_path: dbSqlitePath.trim(),
          url: dbPostgresUrl.trim(),
        },
      });
      await queryClient.invalidateQueries({ queryKey: ["admin-storage"] });
      onNotice(ct("已保存数据库连接配置，重启服务后生效"));
    } catch (error) {
      onError(messageOf(error));
    }
  }

  function renderRunStatus(run: MigrationRun, mode: "forward" | "rollback") {
    const percent = runPercent(run);
    const active = mode === "forward" ? runActive : rollbackActive;
    const activeStep = runActiveStep(run);
    const onCancel = mode === "forward"
      ? () => void cancelForwardMigration()
      : () => void cancelRollbackMigration();
    return (
      <div
        className={styles.migrationStatus}
        data-testid={mode === "forward"
          ? "storage-coordinator-status" : "storage-rollback-status"}
      >
        <div className={styles.migrationStatusHead}>
          <b>{mode === "forward" ? ct("最近迁移") : ct("最近回滚")}</b>
          <span className={`${styles.badge} ${migrationRunTone(run.status)}`}>
            {migrationRunStatusLabel(run.status)}
          </span>
          <span className={styles.migrationMuted}>
            {run.options.targetSqlitePath || run.options.targetDatabaseUrlMasked}
          </span>
          <span className={styles.spacer} />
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
        <div className={styles.migrationProgressRow}>
          <div
            className={styles.migrationBar}
            role="progressbar"
            aria-label={ct("迁移进度")}
            aria-valuemin={0}
            aria-valuemax={100}
            aria-valuenow={percent}
          >
            <span style={{ width: `${percent}%` }} />
          </div>
          <span className={styles.migrationPercent}>{percent}%</span>
        </div>
        {activeStep ? (
          <span className={styles.migrationMuted}>
            {ct("当前步骤：{step}", { step: ct(activeStep) })}
          </span>
        ) : null}
        {run.error ? (
          <p className={styles.migrationError}>
            {ct("错误：{error}", { error: run.error })}
          </p>
        ) : null}
        <div className={styles.coordinatorSteps}>
          {run.steps.map((step) => (
            <div
              key={step.stepKey}
              className={styles.coordinatorStep}
              data-testid={mode === "forward"
                ? `storage-coordinator-step-${step.stepKey}`
                : `storage-rollback-step-${step.stepKey}`}
            >
              <div className={styles.coordinatorStepHead}>
                <span>{step.seq}. {ct(step.title)}</span>
                <span className={`${styles.badge} ${migrationStepTone(step.status)}`}>
                  {migrationStepStatusLabel(step.status)}
                </span>
              </div>
              {step.status === "running" ? (
                <div className={styles.migrationBar}>
                  <span style={{
                    width: `${Math.max(0, Math.min(100, step.progress * 100))}%`,
                  }} />
                </div>
              ) : null}
              {step.message ? (
                <span className={styles.migrationMuted}>{step.message}</span>
              ) : null}
            </div>
          ))}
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
          <h2>{ct("运行数据库")}</h2>
          <p>{ct("应用数据库与文件存储是两套独立配置；SQLite 与 PostgreSQL 连接配置可同时保留，按需选择当前运行数据库。")}</p>
        </div>
        <span className={styles.migrationMuted}>
          {ct("当前运行数据库：{driver}", {
            driver: database?.driver === "postgresql" ? "PostgreSQL" : "SQLite",
          })}
        </span>
        <div className={styles.migrationGrid}>
          <label className={styles.field}>
            <span>{ct("数据库类型")}</span>
            <select
              data-testid="storage-database-driver"
              value={dbDriver}
              disabled={!rawConfig || saveAppConfig.isPending}
              onChange={(event) => setDbDriver(event.target.value)}
            >
              <option value="sqlite">SQLite</option>
              <option value="postgresql">PostgreSQL</option>
            </select>
          </label>
          <label className={styles.field}>
            <span>{ct("SQLite 文件")}</span>
            <input
              data-testid="storage-database-sqlite"
              value={dbSqlitePath}
              disabled={!rawConfig || saveAppConfig.isPending}
              placeholder={database?.sqlitePath || snapshot?.db.path || "data/polyopus.db"}
              onChange={(event) => setDbSqlitePath(event.target.value)}
            />
          </label>
        </div>
        <label className={styles.field}>
          <span>{ct("PostgreSQL 连接串")}</span>
          <input
            data-testid="storage-database-postgres"
            value={dbPostgresUrl}
            disabled={!rawConfig || saveAppConfig.isPending}
            placeholder="postgresql://user:pass@127.0.0.1:5432/polyopus"
            onChange={(event) => setDbPostgresUrl(event.target.value)}
          />
        </label>
        <div className={styles.migrationActions}>
          <span className={styles.migrationHint}>
            {ct("保存只修改连接配置；SQLite 与 PostgreSQL 之间的数据切换请使用「完整热迁移」或「回滚到 SQLite」，保存后需重启服务生效。")}
          </span>
          <span className={styles.spacer} />
          <Button
            size="sm"
            data-testid="storage-database-save"
            loading={saveAppConfig.isPending}
            disabled={!rawConfig || !dbDraftReady || saveAppConfig.isPending}
            onClick={() => void saveDatabaseConfig()}
          >
            {ct("保存数据库配置")}
          </Button>
        </div>
      </section>

      <div className={styles.migrationSubTabsCard}>
        <Tabs
          ariaLabel={ct("迁移与回滚")}
          value={sub}
          onChange={setSub}
          variant="segmented"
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
          <div className={styles.migrationGrid}>
            <label className={styles.field}>
              <span>{ct("迁移方向")}</span>
              <select
                data-testid="storage-migration-direction"
                value={migrationDirection}
                disabled={migrationRunning}
                onChange={(event) => setMigrationDirection(
                  event.target.value as StorageMigrationDirection,
                )}
              >
                <option value="local_to_s3">{ct("本地 → 对象存储")}</option>
                <option value="s3_to_local">{ct("对象存储 → 本地")}</option>
              </select>
            </label>
            <div className={styles.field}>
              <span>{ct("文件类别")}</span>
              <div className={styles.migrationChecks}>
                {STORAGE_MIGRATION_CATEGORIES.map((item) => (
                  <label key={item.key} className={styles.migrationCheck}>
                    <input
                      type="checkbox"
                      data-testid={`storage-migration-category-${item.key}`}
                      checked={migrationCategories.includes(item.key)}
                      disabled={migrationRunning}
                      onChange={() => toggleMigrationCategory(item.key)}
                    />
                    <span>{ct(item.label)}</span>
                  </label>
                ))}
              </div>
            </div>
          </div>
          <div className={styles.migrationOptions}>
            <label className={styles.migrationCheck}>
              <input
                type="checkbox"
                data-testid="storage-migration-delete"
                checked={migrationDelete}
                disabled={migrationRunning}
                onChange={(event) => setMigrationDelete(event.target.checked)}
              />
              <span>{ct("同时同步删除（使用墓碑记录）")}</span>
            </label>
            <label className={styles.migrationCheck}>
              <input
                type="checkbox"
                data-testid="storage-migration-dry-run"
                checked={migrationDryRun}
                disabled={migrationRunning}
                onChange={(event) => setMigrationDryRun(event.target.checked)}
              />
              <span>{ct("仅预演，不写入目标存储")}</span>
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
              disabled={migrationRunning}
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
              <div className={styles.migrationProgressRow}>
                <div
                  className={styles.migrationBar}
                  role="progressbar"
                  aria-label={ct("迁移进度")}
                  aria-valuemin={0}
                  aria-valuemax={100}
                  aria-valuenow={progressPercent}
                >
                  <span style={{ width: `${progressPercent}%` }} />
                </div>
                <span className={styles.migrationPercent}>
                  {Math.round(progressPercent)}%
                </span>
              </div>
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
              {currentJob.error ? (
                <p className={styles.migrationError}>
                  {ct("错误：{error}", { error: currentJob.error })}
                </p>
              ) : null}
              {currentSummary ? (
                <div className={styles.migrationSummary}>
                  <p>
                    {currentSummary.ok
                      ? ct("迁移并校验完成")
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
          <label className={styles.field}>
            <span>{ct("目标 PostgreSQL 连接串")}</span>
            <input
              data-testid="storage-coordinator-target"
              type="text"
              autoComplete="off"
              value={targetDatabaseUrl}
              disabled={runActive}
              placeholder="postgresql://user:pass@127.0.0.1:5432/polyopus"
              onChange={(event) => setTargetDatabaseUrl(event.target.value)}
            />
          </label>
          {database && !database.postgresConfigured ? (
            <span className={styles.migrationHint}>
              {ct("当前配置中未发现 PostgreSQL 连接串，请先配置或手动填写目标连接串。")}
            </span>
          ) : null}
          <div className={styles.migrationOptions}>
            <label className={styles.migrationCheck}>
              <input
                type="checkbox"
                data-testid="storage-coordinator-apply-switch"
                checked={applySwitch}
                disabled={runActive}
                onChange={(event) => setApplySwitch(event.target.checked)}
              />
              <span>{ct("校验通过后原子切换 config.json")}</span>
            </label>
            <span className={styles.migrationHint}>
              {ct("不勾选时只执行迁移与校验，不改变当前运行配置。")}
            </span>
          </div>
          <div className={styles.migrationActions}>
            <span className={styles.migrationHint}>
              {ct("使用上方选择的方向与文件类别；完整迁移默认在最终屏障内追平数据库与文件。")}
            </span>
            <span className={styles.spacer} />
            <Button
              size="sm"
              data-testid="storage-coordinator-start"
              loading={startMigrationRun.isPending}
              disabled={runActive}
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
          <label className={styles.field}>
            <span>{ct("目标 SQLite 文件路径（留空使用当前配置路径）")}</span>
            <input
              data-testid="storage-rollback-target"
              value={rollbackTargetValue}
              disabled={rollbackActive}
              placeholder="data/polyopus.db"
              onChange={(event) => setTargetSqlitePath(event.target.value)}
            />
          </label>
          <div className={styles.migrationOptions}>
            <label className={styles.migrationCheck}>
              <input
                type="checkbox"
                data-testid="storage-rollback-apply-switch"
                checked={rollbackApplySwitch}
                disabled={rollbackActive}
                onChange={(event) => setRollbackApplySwitch(event.target.checked)}
              />
              <span>{ct("校验通过后切换 config.json 到 SQLite")}</span>
            </label>
            <span className={styles.migrationHint}>
              {ct("回滚会先暂停写入并等待 worker 排空；旧 SQLite 会保留为备份。")}
            </span>
          </div>
          <div className={styles.migrationActions}>
            <span className={styles.migrationHint}>
              {ct("使用上方选择的文件类别；回滚方向固定为对象存储 → 本地。")}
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
          </div>
          {trashQuery.isLoading ? (
            <p className={styles.migrationMuted}>{ct("加载回收区…")}</p>
          ) : trashQuery.isError ? (
            <p className={styles.migrationError}>{ct("回收区加载失败")}</p>
          ) : trashRows.length === 0 ? (
            <p className={styles.migrationMuted}>{ct("回收区为空")}</p>
          ) : (
            <div className={styles.coordinatorSteps}>
              {trashRows.map((row) => (
                <div key={row.trashId} className={styles.coordinatorStep}>
                  <div className={styles.coordinatorStepHead}>
                    <b>{migrationCategoryLabel(row.category)}</b>
                    <span className={styles.migrationMuted}>{bytes(row.size)}</span>
                    <span className={styles.spacer} />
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
                      onClick={() => void purgeTrashItem(row)}
                    >
                      {ct("永久清理")}
                    </Button>
                  </div>
                  <span className={styles.migrationMuted}>{row.key}</span>
                </div>
              ))}
            </div>
          )}
        </section>
      ) : null}
    </div>
  );
}
