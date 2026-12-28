/** Admin storage: Octop-style storage management with backend gallery and backend CRUD. */

import { useEffect, useRef, useState } from "react";
import { Button, Dialog, ErrorState, Loading, Tabs } from "@/components/ui";
import icons from "@/layouts/icons";
import {
  useCancelStorageMigration,
  useCancelStorageMigrationRun,
  useCreateStorageBackend,
  useProbeStorageBackend,
  usePurgeStorageTrash,
  useRemoveStorageBackend,
  useRestoreStorageTrash,
  useSetDefaultStorageBackend,
  useStartStorageMigration,
  useStartStorageMigrationRun,
  useStartStorageRollback,
  useStorageBackends,
  useStorageMigration,
  useStorageMigrationRun,
  useStorageMigrationRuns,
  useStorageMigrations,
  useStorageSnapshot,
  useStorageTrash,
  useUpdateStorageBackend,
} from "@/features/admin/api";
import type {
  MigrationRunStatus,
  MigrationStepStatus,
  StorageBackendConfig,
  StorageBackendKind,
  StorageBackendRow,
  StorageBackendStatus,
  StorageMigrationCategory,
  StorageMigrationDirection,
  StorageMigrationStatus,
  StorageTrashRow,
} from "@/lib/api/wire";
import { adminOpsText, useAdminOpsT } from "@/lib/adminOpsI18n";
import styles from "./AdminConfig.module.css";

function bytes(value: number): string {
  if (value < 1024) return `${value} B`;
  if (value < 1024 ** 2) return `${(value / 1024).toFixed(1)} KB`;
  if (value < 1024 ** 3) return `${(value / 1024 ** 2).toFixed(1)} MB`;
  return `${(value / 1024 ** 3).toFixed(2)} GB`;
}

function messageOf(error: unknown): string {
  return error instanceof Error ? error.message : adminOpsText("操作失败");
}

function statusTone(status: StorageBackendStatus): string {
  if (status === "active") return styles.badgeGreen;
  if (status === "error") return styles.badgeRed;
  return styles.badgeNeutral;
}

function statusLabel(status: StorageBackendStatus): string {
  if (status === "active") return adminOpsText("可用");
  if (status === "error") return adminOpsText("异常");
  return adminOpsText("已停用");
}

const STORAGE_MIGRATION_CATEGORIES: Array<{
  key: StorageMigrationCategory;
  label: string;
}> = [
  { key: "attachments", label: "附件" },
  { key: "exports", label: "导出文件" },
  { key: "plugins", label: "插件包与 UI" },
  { key: "workspace", label: "工作区文件" },
];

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

function StorageIcon({ path, size = 16 }: { path: string; size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none"
      stroke="currentColor" strokeWidth="1.8" strokeLinecap="round"
      strokeLinejoin="round" aria-hidden="true">
      <path d={path} />
    </svg>
  );
}

type StorageSubTab = "mine" | "types";

interface StorageTypePreset {
  key: string;
  name: string;
  badge: string;
  badgeTone: string;
  description: string;
  kind: StorageBackendKind | null;
  initial: string;
  tone: string;
  endpointHint?: string;
  regionHint?: string;
  rootHint?: string;
}

const STORAGE_TYPES: StorageTypePreset[] = [
  {
    key: "cos", name: "腾讯云 COS", badge: "对象存储", badgeTone: "badgeBlue",
    description: "腾讯云对象存储，国内访问延迟低，支持 CDN 加速与大文件分片上传，适合国内部署。",
    kind: "s3", initial: "云", tone: "icon0",
    endpointHint: "https://cos.ap-guangzhou.myqcloud.com", regionHint: "ap-guangzhou",
  },
  {
    key: "s3", name: "Amazon S3", badge: "对象存储", badgeTone: "badgeBlue",
    description: "Amazon S3，业界标准对象存储；协议兼容大多数云厂商，适合跨区域部署。",
    kind: "s3", initial: "S", tone: "icon1", regionHint: "us-east-1",
  },
  {
    key: "oss", name: "阿里云 OSS", badge: "对象存储", badgeTone: "badgeBlue",
    description: "阿里云对象存储 OSS，适合同阿里云生态；内网访问免流量费，支持生命周期与冷热分层。",
    kind: "s3", initial: "O", tone: "icon3",
    endpointHint: "https://oss-cn-hangzhou.aliyuncs.com", regionHint: "cn-hangzhou",
  },
  {
    key: "obs", name: "华为云 OBS", badge: "对象存储", badgeTone: "badgeBlue",
    description: "华为云对象存储 OBS，适合华为云生态；兼容 S3 接口，支持多级存储与并行文件语义。",
    kind: "s3", initial: "华", tone: "icon0",
    endpointHint: "https://obs.cn-north-4.myhuaweicloud.com", regionHint: "cn-north-4",
  },
  {
    key: "tos", name: "火山引擎 TOS", badge: "对象存储", badgeTone: "badgeBlue",
    description: "火山引擎 TOS，使用官方 SDK，需要填写 Bucket、Region 和 Endpoint。",
    kind: "s3", initial: "火", tone: "icon2",
    endpointHint: "https://tos-cn-beijing.volces.com", regionHint: "cn-beijing",
  },
  {
    key: "local", name: "本地文件系统", badge: "本地", badgeTone: "badgeGreen",
    description: "挂载宿主机本地目录作为工作区，读写最快、无网络依赖，适合开发调试与单机部署。",
    kind: "local", initial: "本", tone: "icon3",
    rootHint: "例如 E:\\polyopus-workspaces",
  },
  {
    key: "local-env", name: "本地完整环境", badge: "本地", badgeTone: "badgeGreen",
    description: "在宿主机本地 Shell 中执行命令，支持超时与环境变量隔离；专家可直接使用宿主工具链。",
    kind: null, initial: "终", tone: "icon0",
  },
  {
    key: "docker", name: "Docker 沙箱", badge: "沙箱", badgeTone: "badgeAmber",
    description: "在本机 Docker 容器内执行代码，不挂载宿主工作区；容器按 sandbox_scope 复用与命名。",
    kind: null, initial: "D", tone: "icon1",
  },
  {
    key: "opensandbox", name: "OpenSandbox", badge: "沙箱", badgeTone: "badgeAmber",
    description: "远程 OpenSandbox 沙箱，专家启动时创建、停止时销毁；启用该后端会自动安装官方 SDK。",
    kind: null, initial: "O", tone: "icon3",
  },
  {
    key: "postgres", name: "PostgreSQL 工作区存储", badge: "工作区存储", badgeTone: "badgeNeutral",
    description: "将 PostgreSQL 用作专家工作区文件后端（当前尚未接入）；运行数据库的 PostgreSQL 连接请在「应用设置 → 应用配置 → 数据库」中配置。",
    kind: null, initial: "P", tone: "icon1",
  },
  {
    key: "s3-custom", name: "自定义（S3 兼容）", badge: "对象存储", badgeTone: "badgeBlue",
    description: "任意 S3 兼容服务，如 MinIO、Ceph、Cloudflare R2；需自行填写 Endpoint 与访问密钥。",
    kind: "s3", initial: "S", tone: "icon2",
    endpointHint: "https://minio.example.com", regionHint: "us-east-1",
  },
];

interface FormState {
  name: string;
  kind: StorageBackendKind;
  rootDir: string;
  endpoint: string;
  region: string;
  bucket: string;
  prefix: string;
  accessKeyId: string;
  secretAccessKey: string;
  forcePathStyle: boolean;
  status: StorageBackendStatus;
}

function formOf(row: StorageBackendRow | null): FormState {
  const config = row?.config ?? {};
  return {
    name: row?.name ?? "",
    kind: row?.kind ?? "local",
    rootDir: config.rootDir ?? "",
    endpoint: config.endpoint ?? "",
    region: config.region ?? "",
    bucket: config.bucket ?? "",
    prefix: config.prefix ?? "",
    accessKeyId: config.accessKeyId ?? "",
    secretAccessKey: "",
    forcePathStyle: config.forcePathStyle ?? true,
    status: row?.status === "error" ? "active" : row?.status ?? "active",
  };
}

function configOf(form: FormState): StorageBackendConfig {
  if (form.kind === "local") {
    return { rootDir: form.rootDir.trim() };
  }
  return {
    endpoint: form.endpoint.trim(),
    region: form.region.trim(),
    bucket: form.bucket.trim(),
    prefix: form.prefix.trim(),
    accessKeyId: form.accessKeyId.trim(),
    forcePathStyle: form.forcePathStyle,
  };
}

function normalizeLocalPath(value: string): string {
  return value.trim().replace(/[\\/]+$/, "").replace(/\\/g, "/").toLowerCase();
}

function normalizePrefix(value: string): string {
  return value.trim().replace(/\\/g, "/").replace(/^\/+|\/+$/g, "");
}

function locationChanged(
  editing: StorageBackendRow | null, form: FormState,
): boolean {
  if (!editing) return false;
  if (editing.kind === "local") {
    return normalizeLocalPath(editing.config.rootDir ?? "")
      !== normalizeLocalPath(form.rootDir);
  }
  return (editing.config.bucket ?? "").trim() !== form.bucket.trim()
    || normalizePrefix(editing.config.prefix ?? "") !== normalizePrefix(form.prefix);
}

export function AdminStorageTab({
  onNotice, onError,
}: {
  onNotice: (message: string) => void;
  onError: (message: string) => void;
}) {
  const ct = useAdminOpsT();
  const snapshot = useStorageSnapshot();
  const query = useStorageBackends();
  const create = useCreateStorageBackend();
  const update = useUpdateStorageBackend();
  const remove = useRemoveStorageBackend();
  const probe = useProbeStorageBackend();
  const setDefault = useSetDefaultStorageBackend();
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
  const [targetDatabaseUrl, setTargetDatabaseUrl] = useState("");
  const [targetUrlInitialized, setTargetUrlInitialized] = useState(false);
  const [applySwitch, setApplySwitch] = useState(false);
  const [activeRunId, setActiveRunId] = useState<string | null>(null);
  const [targetSqlitePath, setTargetSqlitePath] = useState("");
  const [rollbackApplySwitch, setRollbackApplySwitch] = useState(true);
  const [activeRollbackRunId, setActiveRollbackRunId] = useState<string | null>(
    null,
  );
  const [sub, setSub] = useState<StorageSubTab>("mine");
  const [creating, setCreating] = useState(false);
  const [editing, setEditing] = useState<StorageBackendRow | null>(null);
  const [deleting, setDeleting] = useState<StorageBackendRow | null>(null);
  const [detailOpen, setDetailOpen] = useState(false);
  const [form, setForm] = useState<FormState>(formOf(null));
  const [preset, setPreset] = useState<StorageTypePreset | null>(null);
  const [showSecret, setShowSecret] = useState(false);
  const [migrateData, setMigrateData] = useState(true);
  const [migrationDirection, setMigrationDirection] = useState<StorageMigrationDirection>(
    "local_to_s3",
  );
  const [migrationCategories, setMigrationCategories] = useState<
    StorageMigrationCategory[]
  >(() => STORAGE_MIGRATION_CATEGORIES.map((item) => item.key));
  const [migrationDelete, setMigrationDelete] = useState(false);
  const [migrationDryRun, setMigrationDryRun] = useState(false);
  const [activeJobId, setActiveJobId] = useState<string | null>(null);
  const editorRef = useRef<HTMLDivElement | null>(null);

  const rows = query.data?.items ?? [];
  const data = snapshot.data;
  const saving = create.isPending || update.isPending;
  const pathChanged = locationChanged(editing, form);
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
  const rollbackTargetDefault = data?.database?.sqlitePath || data?.db.path || "";
  const rollbackTargetValue = targetSqlitePath || rollbackTargetDefault;

  useEffect(() => {
    setShowSecret(false);
  }, [creating, editing]);

  useEffect(() => {
    if (targetUrlInitialized || !data?.database) return;
    setTargetDatabaseUrl(data.database.postgresUrl || "");
    setTargetUrlInitialized(true);
  }, [data, targetUrlInitialized]);

  function set<K extends keyof FormState>(key: K, value: FormState[K]) {
    setForm((current) => ({ ...current, [key]: value }));
  }

  function openCreate() {
    setForm(formOf(null));
    setPreset(null);
    setEditing(null);
    setMigrateData(true);
    setCreating(true);
  }

  function openEdit(row: StorageBackendRow) {
    setForm(formOf(row));
    setPreset(null);
    setEditing(row);
    setMigrateData(true);
    setCreating(false);
  }

  function openType(presetItem: StorageTypePreset) {
    if (!presetItem.kind) {
      onError(ct("「{name}」存储类型尚未接入", { name: ct(presetItem.name) }));
      return;
    }
    const base = formOf(null);
    setForm({
      ...base,
      name: presetItem.key === "s3-custom" ? "" : ct(presetItem.name),
      kind: presetItem.kind,
      region: presetItem.regionHint ?? "",
    });
    setPreset(presetItem);
    setEditing(null);
    setCreating(true);
  }

  function closeEditor() {
    setCreating(false);
    setEditing(null);
    setPreset(null);
  }

  async function save() {
    const body = {
      name: form.name.trim(),
      kind: form.kind,
      config: configOf(form),
      secretAccessKey: form.secretAccessKey.trim() || undefined,
      status: form.status,
    };
    try {
      if (editing) {
        const result = await update.mutateAsync({
          backendId: editing.backendId,
          ...body,
          ...(pathChanged ? { migrateData } : {}),
        });
        let note = ct("已更新存储后端 {name}", { name: body.name });
        if (result.migration) {
          note += result.migration.copiedFiles > 0
            ? ct("，已复制 {n} 个文件到新路径（旧数据保留）", {
              n: result.migration.copiedFiles,
            })
            : ct("，旧路径没有需要迁移的文件");
        } else if (pathChanged && !migrateData) {
          note += ct("；旧路径数据未迁移");
        }
        onNotice(note);
      } else {
        await create.mutateAsync(body);
        onNotice(ct("已添加存储后端 {name}", { name: body.name }));
        setSub("mine");
      }
      closeEditor();
    } catch (error) {
      onError(messageOf(error));
    }
  }

  async function runProbe(row: StorageBackendRow) {
    try {
      const result = await probe.mutateAsync(row.backendId);
      if (result.ok) {
        onNotice(ct("{name} 探测通过 · {latencyMs}ms", {
          name: row.name,
          latencyMs: result.latencyMs,
        }));
      } else {
        onError(ct("{name} 探测失败：{message}", {
          name: row.name,
          message: result.message,
        }));
      }
    } catch (error) {
      onError(messageOf(error));
    }
  }

  async function confirmDelete() {
    if (!deleting) return;
    try {
      await remove.mutateAsync(deleting.backendId);
      onNotice(ct("已删除存储后端 {name}；底层数据未被删除", { name: deleting.name }));
      setDeleting(null);
    } catch (error) {
      onError(messageOf(error));
    }
  }

  async function makeDefault(row: StorageBackendRow) {
    try {
      await setDefault.mutateAsync(row.backendId);
      onNotice(ct("已将默认存储切换为 {name}；已有文件不会自动迁移", {
        name: row.name,
      }));
    } catch (error) {
      onError(messageOf(error));
    }
  }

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

  const endpointPlaceholder = preset?.endpointHint || "https://oss-cn-hangzhou.aliyuncs.com";
  const regionPlaceholder = preset?.regionHint || "us-east-1";
  const rootPlaceholder = ct(preset?.rootHint || "E:\\polyopus-workspaces");

  return (
    <div className={styles.page}>
      <div className={styles.storageTabsCard}>
        <Tabs
          ariaLabel={ct("存储管理")}
          value={sub}
          onChange={(next) => setSub(next)}
          size="lg"
          items={[
            {
              key: "mine",
              testId: "admin-storage-tab-mine",
              label: (
                <span className={styles.storageTabLabel}>
                  <StorageIcon path={icons.database} size={14} />
                  {ct("我的存储")}
                </span>
              ),
            },
            {
              key: "types",
              testId: "admin-storage-tab-types",
              label: (
                <span className={styles.storageTabLabel}>
                  <StorageIcon path={icons.grid} size={14} />
                  {ct("支持存储类型")}
                </span>
              ),
            },
          ]}
        />
      </div>

      {sub === "mine" ? (
        <>
          <div className={styles.storageToolbar}>
            <div>
              <h2>{ct("我的存储")}</h2>
              <p>{ct("为专家工作区添加本地目录或对象存储后端；默认工作区始终可用。")}</p>
            </div>
            <div className={styles.storageToolbarActions}>
              <Button
                size="sm"
                variant="outline"
                onClick={() => void query.refetch()}
              >
                {ct("刷新")}
              </Button>
              <Button
                size="sm"
                data-testid="storage-backend-new"
                onClick={openCreate}
              >
                {ct("＋ 添加存储后端")}
              </Button>
            </div>
          </div>

          {query.isLoading ? (
            <Loading label={ct("加载存储后端…")} />
          ) : query.isError ? (
            <ErrorState message={ct("存储后端加载失败")} onRetry={() => void query.refetch()} />
          ) : rows.length === 0 ? (
            <section className={styles.storageEmptyWrap}>
              <div className={styles.storageEmptyCard}>
                <span className={styles.storageEmptyIcon}>
                  <StorageIcon path={icons.package} size={38} />
                </span>
                <h2>{ct("还没有存储后端")}</h2>
                <p className={styles.storageEmptyDesc}>
                  {ct("存储后端是给专家用的工作区：本地目录、对象存储、沙箱或数据库。 配好后按名称挂到专家上即可。")}
                </p>
                <Button
                  data-testid="storage-browse-types"
                  onClick={() => setSub("types")}
                >
                  <StorageIcon path={icons.grid} size={14} />
                  {ct("浏览支持存储类型")}
                </Button>
              </div>
            </section>
          ) : (
            <div className={styles.backendGrid}>
              {rows.map((row) => (
                <article
                  key={row.backendId}
                  className={styles.backendCard}
                  data-testid="storage-backend-card"
                >
                  <div className={styles.backendTop}>
                    <span className={styles.backendIcon}>
                      {ct(row.kind === "s3" ? "云" : "本")}
                    </span>
                    <div className={styles.backendBody}>
                      <b>{row.isDefault ? ct("实例默认工作区") : row.name}</b>
                      <span title={row.rootHint}>
                        {ct(row.kind === "s3" ? "S3 兼容 · 远端" : "本地目录 · 读写")}
                        {" · "}
                        {row.rootHint || "—"}
                      </span>
                    </div>
                    {row.isDefault ? (
                      <span className={`${styles.badge} ${styles.badgeBlue}`}>
                        {ct("系统默认")}
                      </span>
                    ) : null}
                    <span className={`${styles.badge} ${statusTone(row.status)}`}>
                      {statusLabel(row.status)}
                    </span>
                  </div>
                  {row.isDefault && data ? (
                    <div className={styles.backendFoot}>
                      <span className={styles.backendMuted}>
                        {ct("{n} 个文件 · {size}", {
                          n: data.workspace.files,
                          size: bytes(data.workspace.bytes),
                        })}
                      </span>
                      <span className={styles.spacer} />
                      <Button
                        size="sm"
                        variant="ghost"
                        data-testid="storage-default-detail"
                        onClick={() => setDetailOpen(true)}
                      >
                        {ct("查看路径")}
                      </Button>
                    </div>
                  ) : (
                    <>
                      {row.config.lastError ? (
                        <p className={styles.backendMuted} title={row.config.lastError}>
                          {ct("最近错误：{error}", { error: row.config.lastError })}
                        </p>
                      ) : null}
                      <div className={styles.backendFoot}>
                        <Button
                          size="sm"
                          variant="outline"
                          data-testid="storage-backend-default"
                          disabled={row.status !== "active"}
                          loading={setDefault.isPending}
                          onClick={() => void makeDefault(row)}
                        >
                          {ct("设为默认存储")}
                        </Button>
                        <Button
                          size="sm"
                          variant="outline"
                          data-testid="storage-backend-edit"
                          onClick={() => openEdit(row)}
                        >
                          {ct("编辑")}
                        </Button>
                        <Button
                          size="sm"
                          variant="ghost"
                          data-testid="storage-backend-probe"
                          loading={probe.isPending}
                          onClick={() => void runProbe(row)}
                        >
                          {ct("探测")}
                        </Button>
                        <Button
                          size="sm"
                          variant="ghost"
                          className={styles.danger}
                          data-testid="storage-backend-delete"
                          onClick={() => setDeleting(row)}
                        >
                          {ct("删除")}
                        </Button>
                      </div>
                    </>
                  )}
                </article>
              ))}
            </div>
          )}

          <section
            className={styles.migrationPanel}
            data-testid="storage-runtime-database-panel"
          >
            <div className={styles.storageTypesHead}>
              <h2>{ct("运行数据库")}</h2>
              <p>{ct("应用数据库与文件存储是两套独立配置；此处显示当前运行数据库，连接与驱动切换在「应用设置 → 应用配置」中修改。")}</p>
            </div>
            <div className={styles.migrationCategories}>
              <div className={styles.migrationCategoryRow}>
                <b>{ct("当前数据库")}</b>
                <span>
                  {data?.database?.driver === "postgresql" ? "PostgreSQL" : "SQLite"}
                </span>
              </div>
              <div className={styles.migrationCategoryRow}>
                <b>{ct("SQLite 文件")}</b>
                <span>{data?.database?.sqlitePath || data?.db.path || "—"}</span>
              </div>
              <div className={styles.migrationCategoryRow}>
                <b>{ct("PostgreSQL 连接")}</b>
                <span>
                  {data?.database?.postgresConfigured
                    ? (data.database.postgresUrlMasked || "—")
                    : ct("未配置")}
                </span>
              </div>
            </div>
          </section>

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
                {migrationRunning ? (
                  <>
                    {currentJob.progress && currentJob.progress.total > 0 ? (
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
                    ) : null}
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
                  </>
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
            {data?.database && !data.database.postgresConfigured ? (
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
            {currentRun ? (
              <div
                className={styles.migrationStatus}
                data-testid="storage-coordinator-status"
              >
                <div className={styles.migrationStatusHead}>
                  <b>{ct("最近迁移")}</b>
                  <span className={`${styles.badge} ${migrationTone(
                    currentRun.status === "queued" ? "pending"
                      : currentRun.status === "running" ? "running"
                        : currentRun.status === "done" ? "done"
                          : currentRun.status === "cancelled" ? "cancelled"
                            : "failed",
                  )}`}>
                    {migrationRunStatusLabel(currentRun.status)}
                  </span>
                  <span className={styles.migrationMuted}>
                    {currentRun.options.targetDatabaseUrlMasked}
                  </span>
                  <span className={styles.spacer} />
                  {runActive ? (
                    <Button
                      size="sm"
                      variant="ghost"
                      data-testid="storage-coordinator-cancel"
                      loading={cancelMigrationRun.isPending}
                      onClick={() => void cancelForwardMigration()}
                    >
                      {ct("取消任务")}
                    </Button>
                  ) : null}
                </div>
                {currentRun.error ? (
                  <p className={styles.migrationError}>
                    {ct("错误：{error}", { error: currentRun.error })}
                  </p>
                ) : null}
                <div className={styles.coordinatorSteps}>
                  {currentRun.steps.map((step) => (
                    <div
                      key={step.stepKey}
                      className={styles.coordinatorStep}
                      data-testid={`storage-coordinator-step-${step.stepKey}`}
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
            ) : null}
          </section>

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
            {currentRollback ? (
              <div
                className={styles.migrationStatus}
                data-testid="storage-rollback-status"
              >
                <div className={styles.migrationStatusHead}>
                  <b>{ct("最近回滚")}</b>
                  <span className={`${styles.badge} ${migrationTone(
                    currentRollback.status === "queued" ? "pending"
                      : currentRollback.status === "running" ? "running"
                        : currentRollback.status === "done" ? "done"
                          : currentRollback.status === "cancelled" ? "cancelled"
                            : "failed",
                  )}`}>
                    {migrationRunStatusLabel(currentRollback.status)}
                  </span>
                  <span className={styles.migrationMuted}>
                    {currentRollback.options.targetSqlitePath
                      || currentRollback.options.targetDatabaseUrlMasked}
                  </span>
                  <span className={styles.spacer} />
                  {rollbackActive ? (
                    <Button
                      size="sm"
                      variant="ghost"
                      data-testid="storage-rollback-cancel"
                      loading={cancelMigrationRun.isPending}
                      onClick={() => void cancelRollbackMigration()}
                    >
                      {ct("取消任务")}
                    </Button>
                  ) : null}
                </div>
                {currentRollback.error ? (
                  <p className={styles.migrationError}>
                    {ct("错误：{error}", { error: currentRollback.error })}
                  </p>
                ) : null}
                <div className={styles.coordinatorSteps}>
                  {currentRollback.steps.map((step) => (
                    <div
                      key={step.stepKey}
                      className={styles.coordinatorStep}
                      data-testid={`storage-rollback-step-${step.stepKey}`}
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
            ) : null}
          </section>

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

          <div className={`${styles.alert} ${styles.alertInfo}`}>
            {data?.note}
            {" "}{ct("数据库连接（SQLite / PostgreSQL）与文件存储分开配置；运行数据库切换请使用完整热迁移或回滚。")}
            {" "}{ct("删除后端只会移除绑定，不会删除本地目录或对象桶；被专家引用时禁止删除。 S3/OSS 通过 S3 兼容 endpoint 接入，凭证加密保存且只写不读。")}
          </div>
        </>
      ) : (
        <section className={styles.storageTypesSection}>
          <div className={styles.storageTypesHead}>
            <h2>{ct("支持存储类型")}</h2>
            <p>{ct("选择一种存储类型添加后端；标有「尚未接入」的类型会在后续版本提供。")}</p>
            <span className={styles.spacer} />
            <Button
              size="sm"
              variant="outline"
              data-testid="storage-backend-new"
              onClick={openCreate}
            >
              {ct("＋ 添加存储后端")}
            </Button>
          </div>
          <div className={styles.storageTypeGrid}>
            {STORAGE_TYPES.map((item) => {
              const supported = item.kind !== null;
              return (
                <button
                  key={item.key}
                  type="button"
                  className={`${styles.storageTypeCard} ${
                    supported ? "" : styles.storageTypeCardDisabled
                  }`}
                  data-testid={`storage-type-card-${item.key}`}
                  disabled={!supported}
                  onClick={() => openType(item)}
                >
                  <div className={styles.storageTypeCardHead}>
                    <span className={`${styles.providerLogo} ${styles[item.tone]}`}>
                      {ct(item.initial)}
                    </span>
                    <div className={styles.storageTypeTitle}>
                      <b>{ct(item.name)}</b>
                      <span className={`${styles.badge} ${styles[item.badgeTone]}`}>
                        {ct(item.badge)}
                      </span>
                    </div>
                    {!supported ? (
                      <span className={`${styles.badge} ${styles.badgeNeutral}`}>
                        {ct("尚未接入")}
                      </span>
                    ) : null}
                  </div>
                  <p>{ct(item.description)}</p>
                  <span className={styles.storageTypeAction}>
                    {supported ? ct("点击配置此存储") : ct("当前版本暂未支持")}
                  </span>
                </button>
              );
            })}
          </div>
        </section>
      )}

      <Dialog
        open={creating || editing !== null}
        onOpenChange={(open) => {
          if (!open) closeEditor();
        }}
        title={editing ? ct("编辑存储后端") : ct("添加存储后端")}
        description={preset
          ? ct(preset.description)
          : ct("保存前会真实探测；探测失败不会保存。修改存储路径时可选择先复制旧数据。")}
        width={620}
        footer={(
          <>
            <Button variant="secondary" onClick={closeEditor}>{ct("取消")}</Button>
            <Button
              data-testid="storage-backend-save"
              loading={saving}
              onClick={() => void save()}
            >
              {ct("保存")}
            </Button>
          </>
        )}
      >
        <div className={styles.form} ref={editorRef}>
          <label className={styles.field}>
            <span>{ct("名称")}</span>
            <input
              data-testid="storage-backend-name"
              value={form.name}
              maxLength={60}
              placeholder={ct("例如：生产环境对象存储")}
              onChange={(event) => set("name", event.target.value)}
            />
          </label>
          <label className={styles.field}>
            <span>{ct("类型")}</span>
            <select
              data-testid="storage-backend-kind"
              value={form.kind}
              disabled={editing !== null}
              onChange={(event) => set("kind", event.target.value as StorageBackendKind)}
            >
              <option value="local">{ct("本地目录")}</option>
              <option value="s3">{ct("S3 兼容（AWS S3 / OSS / COS）")}</option>
            </select>
          </label>

          {form.kind === "local" ? (
            <label className={styles.field}>
              <span>{ct("根目录（绝对路径）")}</span>
              <input
                data-testid="storage-backend-root"
                value={form.rootDir}
                placeholder={rootPlaceholder}
                onChange={(event) => set("rootDir", event.target.value)}
              />
              <p className={styles.hint}>
                {ct("目录不存在会自动创建；实例进程需要有读写权限。")}
              </p>
            </label>
          ) : (
            <>
              <div className={styles.drawerDivider}><span>{ct("对象存储配置")}</span></div>
              <label className={styles.field}>
                <span>{ct("Endpoint（可选，OSS/COS 填写）")}</span>
                <input
                  data-testid="storage-backend-endpoint"
                  className={styles.mono}
                  value={form.endpoint}
                  placeholder={endpointPlaceholder}
                  onChange={(event) => set("endpoint", event.target.value)}
                />
              </label>
              <div className={styles.storageGrid}>
                <label className={styles.field}>
                  <span>Region</span>
                  <input
                    data-testid="storage-backend-region"
                    value={form.region}
                    placeholder={regionPlaceholder}
                    onChange={(event) => set("region", event.target.value)}
                  />
                </label>
                <label className={styles.field}>
                  <span>Bucket</span>
                  <input
                    data-testid="storage-backend-bucket"
                    value={form.bucket}
                    placeholder={ct("bucket 名称")}
                    onChange={(event) => set("bucket", event.target.value)}
                  />
                </label>
              </div>
              <label className={styles.field}>
                <span>{ct("前缀（可选）")}</span>
                <input
                  data-testid="storage-backend-prefix"
                  value={form.prefix}
                  placeholder="polyopus/prod"
                  onChange={(event) => set("prefix", event.target.value)}
                />
              </label>
              <div className={styles.storageGrid}>
                <label className={styles.field}>
                  <span>Access Key ID</span>
                  <input
                    data-testid="storage-backend-access-key"
                    value={form.accessKeyId}
                    onChange={(event) => set("accessKeyId", event.target.value)}
                  />
                </label>
                <label className={styles.field}>
                  <span>Secret Access Key</span>
                  <div className={styles.secretInput}>
                    <input
                      data-testid="storage-backend-secret"
                      type={showSecret ? "text" : "password"}
                      value={form.secretAccessKey}
                      placeholder={editing?.hasSecret ? ct("留空表示不修改") : ""}
                      onChange={(event) => set("secretAccessKey", event.target.value)}
                    />
                    <button
                      type="button"
                      className={styles.secretToggle}
                      aria-label={showSecret ? ct("隐藏密钥") : ct("显示密钥")}
                      onClick={() => setShowSecret((visible) => !visible)}
                    >
                      <StorageIcon path={showSecret ? icons.eyeOff : icons.eye} size={15} />
                    </button>
                  </div>
                </label>
              </div>
              <label className={styles.field}>
                <span>{ct("寻址方式")}</span>
                <select
                  data-testid="storage-backend-force-path"
                  value={form.forcePathStyle ? "path" : "virtual"}
                  onChange={(event) => set("forcePathStyle", event.target.value === "path")}
                >
                  <option value="path">{ct("Path style（OSS/COS/MinIO 推荐）")}</option>
                  <option value="virtual">Virtual-hosted style</option>
                </select>
              </label>
            </>
          )}

          {pathChanged ? (
            <div
              className={`${styles.alert} ${styles.alertWarn} ${styles.storageMigrate}`}
              data-testid="storage-path-change"
            >
              <div>
                <b>{ct("存储位置已变更")}</b>
                <p>
                  {ct("保存后，绑定该后端的专家会改用新路径。")}
                  {migrateData
                    ? ct("系统会先把旧数据复制到新路径；新路径已有同名文件时会取消保存，不会覆盖。")
                    : ct("当前未开启迁移，新路径初始为空，旧数据仍留在原路径。")}
                </p>
                <label className={styles.storageMigrateToggle}>
                  <input
                    type="checkbox"
                    data-testid="storage-backend-migrate"
                    checked={migrateData}
                    onChange={(event) => setMigrateData(event.target.checked)}
                  />
                  {ct("将旧路径数据复制到新路径（推荐）")}
                </label>
                <p className={styles.storageMigrateNote}>
                  {migrateData
                    ? ct("迁移完成后旧路径不会被删除，确认新工作区正常后可手动清理。")
                    : ct("保存后工作区中看不到旧文件，需要手动迁移或改回原路径。")}
                </p>
              </div>
            </div>
          ) : null}

          <label className={styles.field}>
            <span>{ct("状态")}</span>
            <select
              data-testid="storage-backend-status"
              value={form.status}
              onChange={(event) => set("status", event.target.value as StorageBackendStatus)}
            >
              <option value="active">{ct("可用")}</option>
              <option value="disabled">{ct("停用")}</option>
            </select>
          </label>
        </div>
      </Dialog>

      <Dialog
        open={deleting !== null}
        onOpenChange={(open) => {
          if (!open) setDeleting(null);
        }}
        title={ct("删除存储后端")}
        description={ct("只删除绑定配置；底层目录或对象桶不会被删除。被专家引用时会被拒绝。")}
        width={480}
        footer={(
          <>
            <Button variant="secondary" onClick={() => setDeleting(null)}>{ct("取消")}</Button>
            <Button
              variant="danger"
              data-testid="confirm-storage-backend-delete"
              loading={remove.isPending}
              onClick={() => void confirmDelete()}
            >
              {ct("删除")}
            </Button>
          </>
        )}
      >
        <p>{ct("确定删除「{name}」？", { name: deleting?.name ?? "" })}</p>
      </Dialog>

      <Dialog
        open={detailOpen}
        onOpenChange={setDetailOpen}
        title={ct("实例本地数据")}
        description={ct("当前实例使用的 SQLite、数据目录、工作区与备份目录。")}
        width={680}
        footer={<Button variant="secondary" onClick={() => setDetailOpen(false)}>{ct("关闭")}</Button>}
      >
        {data ? (
          <div className={styles.tableWrap}>
            <table className={styles.table}>
              <thead><tr><th>{ct("用途")}</th><th>{ct("路径")}</th><th style={{ textAlign: "right" }}>{ct("占用")}</th></tr></thead>
              <tbody>
                {([
                  [ct("控制面数据库"), data.db.path, data.db.bytes],
                  [ct("数据目录"), data.data.path, data.data.bytes],
                  [ct("工作区"), data.workspace.path, data.workspace.bytes],
                  [ct("备份目录"), data.backups.path, data.backups.bytes],
                ] as const).map(([label, path, size]) => (
                  <tr key={label}>
                    <td>{label}</td>
                    <td className={styles.mono}>{path}</td>
                    <td style={{ textAlign: "right" }}>{bytes(size)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : null}
      </Dialog>
    </div>
  );
}
