/** Admin → 应用设置 / 备份与恢复: snapshots, upload, auto-backup and jobs. */
import { apiErrorMessage } from "@/lib/api/client";

import { useEffect, useRef, useState } from "react";
import {
  Button, Dialog, ErrorState, Loading, Switch,
} from "@/components/ui";
import { useCan } from "@/lib/auth/permissions";
import { adminOpsText, useAdminOpsT } from "@/lib/adminOpsI18n";
import type { BackupRow } from "@/lib/api/wire";
import {
  useBackupAuto,
  useBackups,
  useCreateBackup,
  useDataJobs,
  useImportBackup,
  useRemoveBackup,
  useRestoreBackup,
  useRunBackupAuto,
  useUpdateBackupAuto,
} from "@/features/admin/api";
import styles from "./AdminApp.module.css";

function messageOf(error: unknown): string {
  return apiErrorMessage(error);
}

function statusBadge(status: string): string {
  if (status === "ready" || status === "done" || status === "restored") return styles.badgeGreen;
  if (status === "failed") return styles.badgeRed;
  if (status === "creating" || status === "running" || status === "restoring") {
    return styles.badgeAmber;
  }
  return styles.badge;
}

function fmtTime(ts: number | null): string {
  if (!ts) return "—";
  const date = new Date(ts * 1000);
  const pad = (value: number) => String(value).padStart(2, "0");
  return `${date.getFullYear()}/${pad(date.getMonth() + 1)}/${pad(date.getDate())} `
    + `${pad(date.getHours())}:${pad(date.getMinutes())}`;
}

function sizeLabel(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 ** 2) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / 1024 ** 2).toFixed(1)} MB`;
}

function includesLabel(row: BackupRow): string {
  const includes = row.manifest?.includes;
  if (!includes || typeof includes !== "object") return "—";
  const labels: Record<string, string> = {
    db: adminOpsText("数据库"),
    workspace: adminOpsText("工作区"),
    artifacts: adminOpsText("产物"),
  };
  const names = Object.entries(includes as Record<string, unknown>)
    .filter(([, enabled]) => Boolean(enabled))
    .map(([key]) => labels[key] ?? key);
  return names.length ? names.join(" · ") : "—";
}

const ICON_FILES = "M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z";
const ICON_AUTO = "M12 22a10 10 0 1 0 0-20 10 10 0 0 0 0 20zM12 6v6l4 2";
const ICON_WARN = "M12 9v4M12 17h.01M10.29 3.86 1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0z";
const ICON_INFO = "M12 22a10 10 0 1 0 0-20 10 10 0 0 0 0 20zM12 16v-4M12 8h.01";
const ICON_REFRESH = "M21 12a9 9 0 1 1-9-9c2.52 0 4.93 1 6.74 2.74L21 8M21 3v5h-5";
const ICON_UPLOAD = "M12 16V4m0 0L7 9m5-5 5 5M4 20h16";

function SvgIcon({ path, size = 15 }: { path: string; size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none"
      stroke="currentColor" strokeWidth="1.8" strokeLinecap="round"
      strokeLinejoin="round" aria-hidden="true">
      <path d={path} />
    </svg>
  );
}

export function AdminBackupTab({
  backupDir, onNotice, onError,
}: {
  backupDir?: string;
  onNotice: (message: string) => void;
  onError: (message: string) => void;
}) {
  const ct = useAdminOpsT();
  const canWrite = useCan("admin:write");
  const query = useBackups();
  const auto = useBackupAuto();
  const updateAuto = useUpdateBackupAuto();
  const runAuto = useRunBackupAuto();
  const createBackup = useCreateBackup();
  const importBackup = useImportBackup();
  const restoreBackup = useRestoreBackup();
  const removeBackup = useRemoveBackup();
  const jobs = useDataJobs();

  const [pendingRestore, setPendingRestore] = useState<BackupRow | null>(null);
  const [pendingDelete, setPendingDelete] = useState<BackupRow | null>(null);
  const [form, setForm] = useState({
    autoEnabled: false, intervalHours: "24", retentionCount: "7",
    db: true, workspace: true, artifacts: true,
  });
  const uploadRef = useRef<HTMLInputElement | null>(null);

  useEffect(() => {
    if (!auto.data) return;
    setForm({
      autoEnabled: auto.data.autoEnabled,
      intervalHours: String(auto.data.intervalHours),
      retentionCount: String(auto.data.retentionCount),
      db: auto.data.includes.db !== false,
      workspace: auto.data.includes.workspace !== false,
      artifacts: auto.data.includes.artifacts !== false,
    });
  }, [auto.data]);

  const rows = query.data?.items ?? [];
  const jobRows = jobs.data?.items ?? [];

  function saveAuto() {
    const interval = Number(form.intervalHours);
    const retention = Number(form.retentionCount);
    if (!Number.isFinite(interval) || interval <= 0
      || !Number.isFinite(retention) || retention <= 0) {
      onError(ct("备份间隔与保留数量必须大于 0"));
      return;
    }
    updateAuto.mutate(
      {
        autoEnabled: form.autoEnabled,
        intervalHours: interval,
        retentionCount: retention,
        includes: { db: form.db, workspace: form.workspace, artifacts: form.artifacts },
      },
      {
        onSuccess: () => onNotice(ct("已保存自动备份设置")),
        onError: (error) => onError(messageOf(error)),
      },
    );
  }

  function createNow() {
    createBackup.mutate(
      {
        includes: {
          db: form.db,
          workspace: form.workspace,
          artifacts: form.artifacts,
        },
      },
      {
        onSuccess: (made) => onNotice(ct("备份已创建：{id}…", {
          id: made.backupId.slice(0, 14),
        })),
        onError: (err) => onError(messageOf(err)),
      },
    );
  }

  function onUploadFile(file: File) {
    if (!file.name.toLowerCase().endsWith(".sqlite") && !file.name.toLowerCase().endsWith(".db")) {
      onError(ct("请选择 SQLite 备份文件（.sqlite / .db）"));
      return;
    }
    const reader = new FileReader();
    reader.onload = () => {
      const raw = String(reader.result || "");
      const encoded = raw.includes(",") ? raw.slice(raw.indexOf(",") + 1) : "";
      if (!encoded) {
        onError(ct("读取备份文件失败"));
        return;
      }
      importBackup.mutate(encoded, {
        onSuccess: (row) => onNotice(ct("已上传备份 {id}…", {
          id: row.backupId.slice(0, 14),
        })),
        onError: (err) => onError(messageOf(err)),
      });
    };
    reader.onerror = () => onError(ct("读取备份文件失败"));
    reader.readAsDataURL(file);
    if (uploadRef.current) uploadRef.current.value = "";
  }

  async function confirmRestore() {
    if (!pendingRestore) return;
    try {
      await restoreBackup.mutateAsync(pendingRestore.backupId);
      onNotice(ct("已从 {id}… 恢复", {
        id: pendingRestore.backupId.slice(0, 14),
      }));
    } catch (err) {
      onError(messageOf(err));
    } finally {
      setPendingRestore(null);
    }
  }

  async function confirmDelete() {
    if (!pendingDelete) return;
    try {
      await removeBackup.mutateAsync(pendingDelete.backupId);
      onNotice(ct("备份已删除"));
    } catch (err) {
      onError(messageOf(err));
    } finally {
      setPendingDelete(null);
    }
  }

  return (
    <div className={styles.content} data-testid="admin-backup-panel">
      <div className={styles.tabIntro}>
        <span className={styles.tabIntroIcon}><SvgIcon path={ICON_FILES} size={17} /></span>
        <div>
          <h2>{ct("备份文件")}</h2>
          <p>{ct("系统备份保存在以下目录，可下载或一键恢复。")}</p>
          {backupDir ? <p className={styles.mono}>{backupDir}</p> : null}
        </div>
      </div>

      <div className={styles.warnBanner} data-testid="backup-boundary-note">
        <span className={styles.infoBannerIcon}>
          <SvgIcon path={ICON_INFO} size={14} />
        </span>
        <span>
          {ct("文件迁移只同步附件、导出、插件和工作区，data/backups 备份目录不会随迁移自动上传。PostgreSQL 备份使用 pg_dump，恢复必须恢复到新数据库；本页上传与一键恢复适用于 SQLite 备份。异地备份通过 backup_s3_* 部署配置启用。")}
        </span>
      </div>

      <div className={styles.toolbar}>
        <Button
          size="sm"
          data-testid="backup-create"
          disabled={!canWrite}
          loading={createBackup.isPending}
          onClick={createNow}
        >
          {ct("＋ 新建备份")}
        </Button>
        <Button
          size="sm"
          variant="outline"
          data-testid="backup-upload"
          disabled={!canWrite || importBackup.isPending}
          loading={importBackup.isPending}
          onClick={() => uploadRef.current?.click()}
        >
          <SvgIcon path={ICON_UPLOAD} size={13} />
          {ct("上传备份")}
        </Button>
        <input
          ref={uploadRef}
          type="file"
          accept=".sqlite,.db,application/octet-stream"
          data-testid="backup-upload-input"
          style={{ display: "none" }}
          onChange={(event) => {
            const file = event.target.files?.[0];
            if (file) onUploadFile(file);
          }}
        />
        <Button
          size="sm"
          variant="outline"
          onClick={() => void query.refetch()}
        >
          <SvgIcon path={ICON_REFRESH} size={13} />
          {ct("刷新")}
        </Button>
      </div>

      {query.isLoading ? <Loading label={ct("载入备份…")} /> : query.isError ? (
        <ErrorState message={ct("备份加载失败")} onRetry={() => void query.refetch()} />
      ) : (
        <div className={styles.tableWrap}>
          <table className={styles.table}>
            <thead>
              <tr>
                <th>{ct("文件名")}</th>
                <th style={{ width: 100 }}>{ct("大小")}</th>
                <th style={{ width: 140 }}>{ct("创建时间")}</th>
                <th style={{ width: 140 }}>{ct("修改时间")}</th>
                <th style={{ width: 160 }}>{ct("内容")}</th>
                <th style={{ width: 140 }}>{ct("操作")}</th>
              </tr>
            </thead>
            <tbody>
              {rows.length === 0 ? (
                <tr>
                  <td colSpan={6} className={styles.tableEmpty}>{ct("暂无备份文件")}</td>
                </tr>
              ) : rows.map((row) => (
                <tr key={row.backupId} data-testid="backup-row">
                  <td>
                    <div className={styles.mono}>{row.backupId}</div>
                    <div className={styles.muted}>
                      <span className={`${styles.badge} ${statusBadge(row.status)}`}>
                        {row.status}
                      </span>
                      {row.auto ? (
                        <span className={`${styles.badge} ${styles.badge}`}>{ct("自动")}</span>
                      ) : null}
                    </div>
                  </td>
                  <td>{sizeLabel(row.sizeBytes)}</td>
                  <td className={styles.muted}>{fmtTime(row.createdAt)}</td>
                  <td className={styles.muted}>{fmtTime(row.restoredAt ?? row.createdAt)}</td>
                  <td className={styles.muted}>{includesLabel(row)}</td>
                  <td>
                    <div className={styles.envActions}>
                      <Button
                        size="sm"
                        variant="ghost"
                        disabled={!canWrite || row.status === "creating"}
                        data-testid="backup-restore"
                        onClick={() => setPendingRestore(row)}
                      >
                        {ct("恢复")}
                      </Button>
                      <Button
                        size="sm"
                        variant="ghost"
                        disabled={!canWrite}
                        data-testid="backup-delete"
                        onClick={() => setPendingDelete(row)}
                      >
                        {ct("删除")}
                      </Button>
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      <div className={styles.warnBanner}>
        <span className={styles.infoBannerIcon}><SvgIcon path={ICON_WARN} size={14} /></span>
        <span>
          {ct("恢复只覆盖备份中包含的内容；未包含的内容会保留当前状态。恢复期间依赖数据库的接口可能短暂不可用， 建议在维护窗口操作。若同时修改了反向代理或环境配置，生效仍可能需重启服务。此操作不可撤销。")}
        </span>
      </div>

      <section className={styles.sectionHead}>
        <span className={styles.sectionHeadIcon}><SvgIcon path={ICON_AUTO} size={16} /></span>
        <div>
          <h3>{ct("自动备份")}</h3>
          <p>{ct("按计划将系统备份写入备份目录；保留策略只清理自动备份，不影响手动备份。")}</p>
        </div>
      </section>

      {auto.isLoading ? <Loading label={ct("载入备份设置…")} /> : auto.isError ? (
        <ErrorState message={ct("备份设置加载失败")} onRetry={() => void auto.refetch()} />
      ) : (
        <>
          <div className={styles.autoGrid}>
            <label>{ct("启用自动备份")}</label>
            <Switch
              label={ct("启用自动备份")}
              testId="backup-auto-enabled"
              checked={form.autoEnabled}
              disabled={!canWrite}
              onChange={(next) => setForm({ ...form, autoEnabled: next })}
            />
            <label htmlFor="backup-interval">{ct("备份周期")}</label>
            <select
              id="backup-interval"
              value={form.intervalHours}
              disabled={!canWrite}
              onChange={(event) => setForm({ ...form, intervalHours: event.target.value })}
            >
              <option value="6">{ct("每 6 小时")}</option>
              <option value="12">{ct("每 12 小时")}</option>
              <option value="24">{ct("每天")}</option>
              <option value="48">{ct("每 2 天")}</option>
              <option value="168">{ct("每周")}</option>
              {!["6", "12", "24", "48", "168"].includes(form.intervalHours) ? (
                <option value={form.intervalHours}>
                  {ct("每 {hours} 小时", { hours: form.intervalHours })}
                </option>
              ) : null}
            </select>
            <label htmlFor="backup-retention">{ct("保留最近 N 份")}</label>
            <input
              id="backup-retention"
              type="number"
              min="1"
              value={form.retentionCount}
              disabled={!canWrite}
              onChange={(event) => setForm({ ...form, retentionCount: event.target.value })}
            />
            <label>{ct("备份内容")}</label>
            <div className={styles.checkList}>
              <label className={styles.checkItem}>
                <input type="checkbox" checked disabled />
                <span>{ct("数据库基础数据")} <small>{ct("必选")}</small></span>
              </label>
              <label className={styles.checkItem}>
                <input
                  type="checkbox"
                  checked={form.workspace}
                  disabled={!canWrite}
                  onChange={(event) => setForm({ ...form, workspace: event.target.checked })}
                />
                <span>{ct("专家工作区")}</span>
              </label>
              <label className={styles.checkItem}>
                <input
                  type="checkbox"
                  checked={form.artifacts}
                  disabled={!canWrite}
                  onChange={(event) => setForm({ ...form, artifacts: event.target.checked })}
                />
                <span>{ct("产物清单")}</span>
              </label>
            </div>
            <label>{ct("调度")}</label>
            <span className={styles.muted}>
              {form.autoEnabled
                ? ct("已生效 · 每 {hours} 小时自动备份，保留 {retention} 份", {
                  hours: form.intervalHours,
                  retention: form.retentionCount,
                })
                : ct("未生效")}
            </span>
          </div>
          <div className={styles.actionRow}>
            <Button
              size="sm"
              data-testid="backup-auto-save"
              disabled={!canWrite}
              loading={updateAuto.isPending}
              onClick={saveAuto}
            >
              {ct("保存设置")}
            </Button>
            <Button
              size="sm"
              variant="outline"
              data-testid="backup-auto-run"
              disabled={!canWrite}
              loading={runAuto.isPending}
              onClick={() => runAuto.mutate(undefined, {
                onSuccess: (result) => onNotice(ct("已创建备份 {id}", {
                  id: result.backupId,
                })),
                onError: (error) => onError(messageOf(error)),
              })}
            >
              {ct("立即备份")}
            </Button>
          </div>
        </>
      )}

      <section className={styles.sectionHead}>
        <span className={styles.sectionHeadIcon}>
          <SvgIcon path={ICON_INFO} size={15} />
        </span>
        <div>
          <h3>{ct("数据任务")}</h3>
          <p>{ct("用户数据导出与租户清理任务的进度与产物路径。")}</p>
        </div>
      </section>
      {jobs.isLoading ? <Loading label={ct("载入任务…")} /> : jobs.isError ? (
        <ErrorState message={ct("任务加载失败")} onRetry={() => void jobs.refetch()} />
      ) : jobRows.length === 0 ? (
        <div className={styles.tableEmpty}>{ct("暂无数据任务")}</div>
      ) : (
        <div className={styles.tableWrap}>
          <table className={styles.table}>
            <thead>
              <tr>
                <th>{ct("任务")}</th><th>{ct("类型")}</th><th>{ct("状态")}</th><th>{ct("进度")}</th>
                <th>{ct("产物")}</th><th>{ct("创建时间")}</th>
              </tr>
            </thead>
            <tbody>
              {jobRows.map((row) => (
                <tr key={row.jobId} data-testid="job-row">
                  <td className={styles.mono}>{row.jobId}</td>
                  <td>{row.kind === "export" ? ct("导出") : ct("清理")}</td>
                  <td>
                    <span className={`${styles.badge} ${statusBadge(row.status)}`}>
                      {row.status}
                    </span>
                    {row.error ? <div className={styles.muted}>{row.error.slice(0, 60)}</div> : null}
                  </td>
                  <td>{Math.round(row.progress * 100)}%</td>
                  <td className={styles.muted}>
                    {row.storageRef ? row.storageRef.split(/[\\/]/).pop() : "—"}
                  </td>
                  <td className={styles.muted}>{fmtTime(row.createdAt)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      <Dialog
        open={pendingRestore !== null}
        onOpenChange={(open) => { if (!open) setPendingRestore(null); }}
        title={ct("确认恢复备份")}
        description={ct("当前数据库将被快照内容整体替换（校验通过后执行）。")}
        footer={(
          <>
            <Button variant="ghost" onClick={() => setPendingRestore(null)}>{ct("取消")}</Button>
            <Button
              data-testid="confirm-backup-restore"
              loading={restoreBackup.isPending}
              onClick={() => void confirmRestore()}
            >
              {ct("确认恢复")}
            </Button>
          </>
        )}
      >
        <p className={styles.hint}>{ct("恢复后建议重启服务，使缓存与连接状态一致。")}</p>
      </Dialog>

      <Dialog
        open={pendingDelete !== null}
        onOpenChange={(open) => { if (!open) setPendingDelete(null); }}
        title={ct("确认删除备份")}
        description={pendingDelete
          ? ct("{id} 将被移除。", { id: pendingDelete.backupId })
          : undefined}
        footer={(
          <>
            <Button variant="ghost" onClick={() => setPendingDelete(null)}>{ct("取消")}</Button>
            <Button
              variant="danger"
              loading={removeBackup.isPending}
              onClick={() => void confirmDelete()}
            >
              {ct("确认删除")}
            </Button>
          </>
        )}
      >
        <p className={styles.hint}>{ct("删除后不可恢复；请确认存在其他可用备份。")}</p>
      </Dialog>
    </div>
  );
}
