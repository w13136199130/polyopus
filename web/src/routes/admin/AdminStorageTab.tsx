/** Admin storage: Octop-style storage management with backend gallery and backend CRUD. */
import { apiErrorMessage } from "@/lib/api/client";

import { useEffect, useRef, useState } from "react";
import { Button, Dialog, ErrorState, Loading, Tabs } from "@/components/ui";
import icons from "@/layouts/icons";
import {
  useCreateStorageBackend,
  useProbeStorageBackend,
  useRemoveStorageBackend,
  useSetDefaultStorageBackend,
  useStorageBackends,
  useStorageSnapshot,
  useUpdateStorageBackend,
} from "@/features/admin/api";
import type {
  StorageBackendConfig,
  StorageBackendKind,
  StorageBackendRow,
  StorageBackendStatus,
} from "@/lib/api/wire";
import { adminOpsText, useAdminOpsT } from "@/lib/adminOpsI18n";
import { AdminStorageDataConfigTab } from "./AdminStorageDataConfigTab";
import {
  AdminStorageMigrationTab,
  type MigrationSubTab,
} from "./AdminStorageMigrationTab";
import styles from "./AdminConfig.module.css";

function bytes(value: number): string {
  if (value < 1024) return `${value} B`;
  if (value < 1024 ** 2) return `${(value / 1024).toFixed(1)} KB`;
  if (value < 1024 ** 3) return `${(value / 1024 ** 2).toFixed(1)} MB`;
  return `${(value / 1024 ** 3).toFixed(2)} GB`;
}

function messageOf(error: unknown): string {
  return apiErrorMessage(error);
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

function StorageIcon({ path, size = 16 }: { path: string; size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none"
      stroke="currentColor" strokeWidth="1.8" strokeLinecap="round"
      strokeLinejoin="round" aria-hidden="true">
      <path d={path} />
    </svg>
  );
}

type StorageSubTab = "mine" | "types" | "data" | "migration";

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

const S3_PROVIDER_HOST_HINTS: Record<string, string[]> = {
  cos: ["myqcloud.com"],
  s3: ["amazonaws.com"],
  oss: ["aliyuncs.com"],
  obs: ["myhuaweicloud.com"],
  tos: ["volces.com"],
};

function backendHost(backend: StorageBackendRow): string {
  const endpoint = String(backend.config.endpoint ?? "").trim();
  if (!endpoint) return "";
  try {
    return new URL(
      endpoint.includes("://") ? endpoint : `https://${endpoint}`,
    ).hostname.toLowerCase();
  } catch {
    return endpoint.toLowerCase();
  }
}

function backendMatchesPreset(
  preset: StorageTypePreset, backend: StorageBackendRow,
): boolean {
  if (preset.kind !== backend.kind) return false;
  if (preset.kind === "local") return true;
  const host = backendHost(backend);
  if (preset.key === "s3-custom") {
    return !Object.values(S3_PROVIDER_HOST_HINTS).some((needles) => (
      needles.some((needle) => host.includes(needle))
    ));
  }
  return (S3_PROVIDER_HOST_HINTS[preset.key] ?? [])
    .some((needle) => host.includes(needle));
}

function probeTime(value: unknown): string {
  const epoch = Number(value || 0);
  if (!Number.isFinite(epoch) || epoch <= 0) return "—";
  try {
    return new Date(epoch * 1000).toLocaleString();
  } catch {
    return "—";
  }
}

export function AdminStorageTab({
  onNotice, onError,
}: {
  onNotice: (message: string) => void;
  onError: (message: string) => void;
}) {
  const ct = useAdminOpsT();
  const [sub, setSub] = useState<StorageSubTab>("mine");
  const snapshot = useStorageSnapshot(sub === "mine");
  const query = useStorageBackends();
  const create = useCreateStorageBackend();
  const update = useUpdateStorageBackend();
  const remove = useRemoveStorageBackend();
  const probe = useProbeStorageBackend();
  const setDefault = useSetDefaultStorageBackend();
  const [migrationSub, setMigrationSub] = useState<MigrationSubTab>("files");
  const [creating, setCreating] = useState(false);
  const [editing, setEditing] = useState<StorageBackendRow | null>(null);
  const [deleting, setDeleting] = useState<StorageBackendRow | null>(null);
  const [detailOpen, setDetailOpen] = useState(false);
  const [form, setForm] = useState<FormState>(formOf(null));
  const [preset, setPreset] = useState<StorageTypePreset | null>(null);
  const [showSecret, setShowSecret] = useState(false);
  const [migrateData, setMigrateData] = useState(true);
  const [detailType, setDetailType] = useState<StorageTypePreset | null>(null);
  const [leavePromptOpen, setLeavePromptOpen] = useState(false);
  const initialFormRef = useRef<string>("");
  const editorRef = useRef<HTMLDivElement | null>(null);

  const rows = query.data?.items ?? [];
  const data = snapshot.data;
  const saving = create.isPending || update.isPending;
  const pathChanged = locationChanged(editing, form);
  const backendForPreset = (
    item: StorageTypePreset | null,
  ): StorageBackendRow | null => {
    if (!item) return null;
    const matches = rows.filter((row) => backendMatchesPreset(item, row));
    return matches.find((row) => row.isDefault) ?? matches[0] ?? null;
  };
  const detailBackend = backendForPreset(detailType);
  useEffect(() => {
    setShowSecret(false);
  }, [creating, editing]);


  function set<K extends keyof FormState>(key: K, value: FormState[K]) {
    setForm((current) => ({ ...current, [key]: value }));
  }

  function beginEditor(next: FormState) {
    initialFormRef.current = JSON.stringify(next);
    setForm(next);
  }

  function openCreate() {
    beginEditor(formOf(null));
    setPreset(null);
    setEditing(null);
    setMigrateData(true);
    setCreating(true);
  }

  function openEdit(row: StorageBackendRow) {
    beginEditor(formOf(row));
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
    beginEditor({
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
    setLeavePromptOpen(false);
  }

  function requestCloseEditor() {
    if (JSON.stringify(form) !== initialFormRef.current) {
      setLeavePromptOpen(true);
      return;
    }
    closeEditor();
  }

  function configurePreset(presetItem: StorageTypePreset) {
    if (!presetItem.kind) {
      openType(presetItem);
      return;
    }
    const existing = backendForPreset(presetItem);
    if (existing) {
      openEdit(existing);
    } else {
      openType(presetItem);
    }
  }

  async function save(): Promise<boolean> {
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
      return true;
    } catch (error) {
      onError(messageOf(error));
      return false;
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
            {
              key: "data",
              testId: "admin-storage-tab-data",
              label: (
                <span className={styles.storageTabLabel}>
                  <StorageIcon path={icons.database} size={14} />
                  {ct("数据配置")}
                </span>
              ),
            },
            {
              key: "migration",
              testId: "admin-storage-tab-migration",
              label: (
                <span className={styles.storageTabLabel}>
                  <StorageIcon path={icons.clock} size={14} />
                  {ct("迁移与回滚")}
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
              <p>{ct("管理已配置的存储后端并切换默认存储；新增配置请前往「支持存储类型」。")}</p>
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
                data-testid="storage-goto-types"
                onClick={() => setSub("types")}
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

          <div className={`${styles.alert} ${styles.alertInfo}`}>
            {data?.note}
            {" "}{ct("数据库连接（SQLite / PostgreSQL）与文件存储分开配置；运行数据库切换请使用完整热迁移或回滚。")}
            {" "}{ct("删除后端只会移除绑定，不会删除本地目录或对象桶；被专家引用时禁止删除。 S3/OSS 通过 S3 兼容 endpoint 接入，凭证加密保存且只写不读。")}
          </div>
        </>
      ) : sub === "data" ? (
        <AdminStorageDataConfigTab
          snapshot={snapshot.data}
          onNotice={onNotice}
          onError={onError}
          onOpenMigration={(next) => {
            setMigrationSub(next);
            setSub("migration");
          }}
        />
      ) : sub === "migration" ? (
        <AdminStorageMigrationTab
          snapshot={snapshot.data}
          backends={rows}
          sub={migrationSub}
          onSubChange={setMigrationSub}
          onNotice={onNotice}
          onError={onError}
        />
      ) : (
        <section className={styles.storageTypesSection}>
          <div className={styles.storageTypesHead}>
            <h2>{ct("支持存储类型")}</h2>
            <p>{ct("选择一种存储类型完成配置；添加后可在「我的存储」中查看和切换默认存储。")}</p>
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
          <div className={`${styles.alert} ${styles.alertInfo}`}>
            {ct("这里配置文件/工作区存储类型；运行数据库（SQLite / PostgreSQL）连接配置请前往「数据配置」。")}
          </div>
          <div className={styles.storageTypeGrid}>
            {STORAGE_TYPES.map((item) => {
              const supported = item.kind !== null;
              return (
                <article
                  key={item.key}
                  className={`${styles.storageTypeCard} ${
                    supported ? "" : styles.storageTypeCardDisabled
                  }`}
                  data-testid={`storage-type-card-${item.key}`}
                  role="button"
                  tabIndex={0}
                  aria-disabled={!supported}
                  onClick={() => setDetailType(item)}
                  onKeyDown={(event) => {
                    if (event.key === "Enter" || event.key === " ") {
                      event.preventDefault();
                      setDetailType(item);
                    }
                  }}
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
                    ) : backendForPreset(item) ? (
                      <span className={`${styles.badge} ${styles.badgeGreen}`}>
                        {ct("已配置")}
                      </span>
                    ) : null}
                  </div>
                  <p>{ct(item.description)}</p>
                  <div className={styles.storageTypeActions}>
                    <Button
                      size="sm"
                      variant="outline"
                      data-testid={`storage-type-detail-${item.key}`}
                      onClick={(event) => {
                        event.stopPropagation();
                        setDetailType(item);
                      }}
                    >
                      {ct("查看详情")}
                    </Button>
                    {supported ? (
                      <Button
                        size="sm"
                        data-testid={`storage-type-configure-${item.key}`}
                        onClick={(event) => {
                          event.stopPropagation();
                          configurePreset(item);
                        }}
                      >
                        {backendForPreset(item) ? ct("编辑配置") : ct("配置")}
                      </Button>
                    ) : null}
                  </div>
                </article>
              );
            })}
          </div>
        </section>
      )}

      <Dialog
        open={detailType !== null}
        onOpenChange={(open) => {
          if (!open) setDetailType(null);
        }}
        title={detailType ? ct(detailType.name) : ""}
        description={detailType ? ct(detailType.description) : ""}
        width={620}
        footer={(
          <>
            <Button variant="secondary" onClick={() => setDetailType(null)}>
              {ct("关闭")}
            </Button>
            {detailType && detailType.kind ? (
              <Button
                variant="outline"
                data-testid="storage-type-detail-add"
                onClick={() => {
                  const target = detailType;
                  setDetailType(null);
                  openType(target);
                }}
              >
                {ct("添加新配置")}
              </Button>
            ) : null}
            {detailType && detailType.kind ? (
              <Button
                data-testid="storage-type-detail-configure"
                onClick={() => {
                  const target = detailType;
                  setDetailType(null);
                  configurePreset(target);
                }}
              >
                {detailBackend ? ct("编辑现有配置") : ct("配置")}
              </Button>
            ) : null}
          </>
        )}
      >
        {detailType ? (
          <div className={styles.storageDetail}>
            <div className={styles.dataConfigDetailList}>
              <div className={styles.dataConfigDetailRow}>
                <span>{ct("类型")}</span>
                <b>{ct(detailType.name)}</b>
              </div>
              <div className={styles.dataConfigDetailRow}>
                <span>{ct("分类")}</span>
                <b>{ct(detailType.badge)}</b>
              </div>
              <div className={styles.dataConfigDetailRow}>
                <span>{ct("状态")}</span>
                <b>{detailType.kind ? ct("可用") : ct("当前版本暂未支持")}</b>
              </div>
            </div>
            {detailBackend ? (
              <>
                <div className={styles.drawerDivider}>
                  <span>{ct("已配置后端")}</span>
                </div>
                <div className={styles.storageDetailGrid}>
                  <div className={styles.storageDetailItem}>
                    <span>{ct("名称")}</span>
                    <b>{detailBackend.name}</b>
                  </div>
                  <div className={styles.storageDetailItem}>
                    <span>{ct("后端 ID")}</span>
                    <code>{detailBackend.backendId}</code>
                  </div>
                  <div className={styles.storageDetailItem}>
                    <span>{ct("状态")}</span>
                    <b>{statusLabel(detailBackend.status)}</b>
                  </div>
                  <div className={styles.storageDetailItem}>
                    <span>{ct("默认存储")}</span>
                    <b>{detailBackend.isDefault ? ct("是") : ct("否")}</b>
                  </div>
                  {detailBackend.kind === "local" ? (
                    <div className={`${styles.storageDetailItem} ${styles.storageDetailWide}`}>
                      <span>{ct("根目录")}</span>
                      <code>{detailBackend.config.rootDir || "—"}</code>
                    </div>
                  ) : (
                    <>
                      <div className={`${styles.storageDetailItem} ${styles.storageDetailWide}`}>
                        <span>Endpoint</span>
                        <code>{detailBackend.config.endpoint || "—"}</code>
                      </div>
                      <div className={styles.storageDetailItem}>
                        <span>Region</span>
                        <b>{detailBackend.config.region || "—"}</b>
                      </div>
                      <div className={styles.storageDetailItem}>
                        <span>Bucket</span>
                        <b>{detailBackend.config.bucket || "—"}</b>
                      </div>
                      <div className={styles.storageDetailItem}>
                        <span>{ct("前缀")}</span>
                        <b>{detailBackend.config.prefix || "—"}</b>
                      </div>
                      <div className={styles.storageDetailItem}>
                        <span>Access Key ID</span>
                        <b>{detailBackend.config.accessKeyId || "—"}</b>
                      </div>
                      <div className={styles.storageDetailItem}>
                        <span>Secret Access Key</span>
                        <b>
                          {detailBackend.hasSecret
                            ? ct("已加密保存（不显示）")
                            : ct("未设置")}
                        </b>
                      </div>
                      <div className={styles.storageDetailItem}>
                        <span>{ct("寻址方式")}</span>
                        <b>
                          {detailBackend.config.forcePathStyle === false
                            ? "Virtual-hosted style"
                            : "Path style"}
                        </b>
                      </div>
                    </>
                  )}
                  <div className={styles.storageDetailItem}>
                    <span>{ct("最近探测")}</span>
                    <b>{probeTime(detailBackend.config.lastProbeAt)}</b>
                  </div>
                </div>
                {detailBackend.config.lastError ? (
                  <p className={styles.migrationError}>
                    {ct("最近错误：{error}", {
                      error: detailBackend.config.lastError,
                    })}
                  </p>
                ) : null}
              </>
            ) : (
              <>
                <div className={styles.drawerDivider}>
                  <span>{ct("配置项")}</span>
                </div>
                <div className={styles.storageDetailGrid}>
                  {detailType.kind === "local" ? (
                    <div className={`${styles.storageDetailItem} ${styles.storageDetailWide}`}>
                      <span>{ct("根目录（绝对路径）")}</span>
                      <b>{ct("目录不存在会自动创建；实例进程需要读写权限。")}</b>
                    </div>
                  ) : (
                    <>
                      <div className={styles.storageDetailItem}>
                        <span>Endpoint</span>
                        <b>{detailType.endpointHint || ct("按服务商填写或留空")}</b>
                      </div>
                      <div className={styles.storageDetailItem}>
                        <span>Region</span>
                        <b>{detailType.regionHint || "—"}</b>
                      </div>
                      <div className={styles.storageDetailItem}>
                        <span>Bucket</span>
                        <b>{ct("必填")}</b>
                      </div>
                      <div className={styles.storageDetailItem}>
                        <span>{ct("前缀")}</span>
                        <b>{ct("可选，用于区分目录")}</b>
                      </div>
                      <div className={styles.storageDetailItem}>
                        <span>Access Key ID</span>
                        <b>{ct("必填")}</b>
                      </div>
                      <div className={styles.storageDetailItem}>
                        <span>Secret Access Key</span>
                        <b>{ct("必填，加密保存且不显示")}</b>
                      </div>
                    </>
                  )}
                </div>
                <p className={styles.dataConfigDesc}>
                  {ct("尚未配置该类型的存储后端，点击下方按钮填写配置。")}
                </p>
              </>
            )}
          </div>
        ) : null}
      </Dialog>

      <Dialog
        open={(creating || editing !== null) && !leavePromptOpen}
        onOpenChange={(open) => {
          if (!open) requestCloseEditor();
        }}
        title={editing ? ct("编辑存储后端") : ct("添加存储后端")}
        description={preset
          ? ct(preset.description)
          : ct("保存前会真实探测；探测失败不会保存。修改存储路径时可选择先复制旧数据。")}
        width={620}
        footer={(
          <>
            <Button variant="secondary" onClick={() => requestCloseEditor()}>{ct("取消")}</Button>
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
        open={leavePromptOpen}
        onOpenChange={(open) => {
          if (!open) setLeavePromptOpen(false);
        }}
        title={ct("有未保存的更改")}
        width={430}
        footerVariant="plain"
        footer={(
          <>
            <Button
              size="sm"
              variant="secondary"
              onClick={() => setLeavePromptOpen(false)}
            >
              {ct("继续编辑")}
            </Button>
            <Button
              size="sm"
              variant="secondary"
              data-testid="storage-backend-discard"
              onClick={() => closeEditor()}
            >
              {ct("放弃更改")}
            </Button>
            <Button
              size="sm"
              data-testid="storage-backend-save-and-close"
              loading={saving}
              onClick={() => {
                void save().then((saved) => {
                  if (!saved) setLeavePromptOpen(false);
                });
              }}
            >
              {ct("保存并退出")}
            </Button>
          </>
        )}
      >
        <div className={styles.unsavedPrompt}>
          <span className={styles.unsavedPromptIcon}>!</span>
          <div className={styles.unsavedPromptBody}>
            <b>{ct("当前存储后端配置尚未保存")}</b>
            <p>
              {ct("退出会丢失本次修改；可保存后再退出，或放弃更改。")}
            </p>
          </div>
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
