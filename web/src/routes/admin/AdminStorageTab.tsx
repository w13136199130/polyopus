/** Admin storage: real local/S3-compatible backends with CRUD and probes. */

import { useEffect, useRef, useState } from "react";
import { Button, Dialog, ErrorState, Loading } from "@/components/ui";
import {
  useCreateStorageBackend,
  useProbeStorageBackend,
  useRemoveStorageBackend,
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
import styles from "./AdminConfig.module.css";

function bytes(value: number): string {
  if (value < 1024) return `${value} B`;
  if (value < 1024 ** 2) return `${(value / 1024).toFixed(1)} KB`;
  if (value < 1024 ** 3) return `${(value / 1024 ** 2).toFixed(1)} MB`;
  return `${(value / 1024 ** 3).toFixed(2)} GB`;
}

function messageOf(error: unknown): string {
  return error instanceof Error ? error.message : "操作失败";
}

function statusTone(status: StorageBackendStatus): string {
  if (status === "active") return styles.badgeGreen;
  if (status === "error") return styles.badgeRed;
  return styles.badgeNeutral;
}

function statusLabel(status: StorageBackendStatus): string {
  if (status === "active") return "可用";
  if (status === "error") return "异常";
  return "已停用";
}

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

export function AdminStorageTab({
  onNotice, onError, createSignal,
}: {
  onNotice: (message: string) => void;
  onError: (message: string) => void;
  createSignal: number;
}) {
  const snapshot = useStorageSnapshot();
  const query = useStorageBackends();
  const create = useCreateStorageBackend();
  const update = useUpdateStorageBackend();
  const remove = useRemoveStorageBackend();
  const probe = useProbeStorageBackend();
  const [creating, setCreating] = useState(false);
  const [editing, setEditing] = useState<StorageBackendRow | null>(null);
  const [deleting, setDeleting] = useState<StorageBackendRow | null>(null);
  const [detailOpen, setDetailOpen] = useState(false);
  const [form, setForm] = useState<FormState>(formOf(null));
  const seenCreate = useRef(createSignal);

  useEffect(() => {
    if (createSignal === seenCreate.current) return;
    seenCreate.current = createSignal;
    setForm(formOf(null));
    setEditing(null);
    setCreating(true);
  }, [createSignal]);

  const rows = query.data?.items ?? [];
  const data = snapshot.data;
  const saving = create.isPending || update.isPending;

  function set<K extends keyof FormState>(key: K, value: FormState[K]) {
    setForm((current) => ({ ...current, [key]: value }));
  }

  function openCreate() {
    setForm(formOf(null));
    setEditing(null);
    setCreating(true);
  }

  function openEdit(row: StorageBackendRow) {
    setForm(formOf(row));
    setEditing(row);
    setCreating(false);
  }

  function closeEditor() {
    setCreating(false);
    setEditing(null);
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
        await update.mutateAsync({ backendId: editing.backendId, ...body });
        onNotice(`已更新存储后端 ${body.name}`);
      } else {
        await create.mutateAsync(body);
        onNotice(`已添加存储后端 ${body.name}`);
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
        onNotice(`${row.name} 探测通过 · ${result.latencyMs}ms`);
      } else {
        onError(`${row.name} 探测失败：${result.message}`);
      }
    } catch (error) {
      onError(messageOf(error));
    }
  }

  async function confirmDelete() {
    if (!deleting) return;
    try {
      await remove.mutateAsync(deleting.backendId);
      onNotice(`已删除存储后端 ${deleting.name}；底层数据未被删除`);
      setDeleting(null);
    } catch (error) {
      onError(messageOf(error));
    }
  }

  return (
    <div className={styles.page}>
      <section className={styles.panel}>
        <div className={styles.head}>
          <h2>存储后端</h2>
          <span>专家工作区的本地目录或 S3 兼容对象存储</span>
          <span className={styles.spacer} />
          <Button size="sm" onClick={openCreate}>
            ＋ 添加存储后端
          </Button>
        </div>

        {query.isLoading ? (
          <Loading label="加载存储后端…" />
        ) : query.isError ? (
          <ErrorState message="存储后端加载失败" onRetry={() => void query.refetch()} />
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
                    {row.kind === "s3" ? "云" : "本"}
                  </span>
                  <div className={styles.backendBody}>
                    <b>{row.name}</b>
                    <span title={row.rootHint}>
                      {row.kind === "s3" ? "S3 兼容 · 远端" : "本地目录 · 读写"}
                      {" · "}
                      {row.rootHint || "—"}
                    </span>
                  </div>
                  <span className={`${styles.badge} ${statusTone(row.status)}`}>
                    {statusLabel(row.status)}
                  </span>
                  {row.isDefault ? (
                    <span className={`${styles.badge} ${styles.badgeBlue}`}>系统默认</span>
                  ) : null}
                </div>
                {row.config.lastError ? (
                  <p className={styles.backendMuted} title={row.config.lastError}>
                    最近错误：{row.config.lastError}
                  </p>
                ) : null}
                <div className={styles.backendFoot}>
                  <Button
                    size="sm"
                    variant="outline"
                    data-testid="storage-backend-edit"
                    disabled={row.isDefault}
                    title={row.isDefault ? "系统默认后端不可修改" : undefined}
                    onClick={() => openEdit(row)}
                  >
                    编辑
                  </Button>
                  <Button
                    size="sm"
                    variant="ghost"
                    data-testid="storage-backend-probe"
                    loading={probe.isPending}
                    onClick={() => void runProbe(row)}
                  >
                    探测
                  </Button>
                  <Button
                    size="sm"
                    variant="ghost"
                    className={styles.danger}
                    data-testid="storage-backend-delete"
                    disabled={row.isDefault}
                    title={row.isDefault ? "系统默认后端不可删除" : undefined}
                    onClick={() => setDeleting(row)}
                  >
                    删除
                  </Button>
                </div>
              </article>
            ))}
          </div>
        )}

        <div className={`${styles.alert} ${styles.alertInfo}`}>
          删除后端只会移除绑定，不会删除本地目录或对象桶；被专家引用时禁止删除。
          S3/OSS 通过 S3 兼容 endpoint 接入，凭证加密保存且只写不读。
        </div>
      </section>

      <section className={styles.panel}>
        <div className={styles.head}>
          <h2>实例本地数据</h2>
          <span>默认工作区、数据库与备份</span>
          <span className={styles.spacer} />
          <Button size="sm" variant="ghost" onClick={() => setDetailOpen(true)}>
            查看路径
          </Button>
        </div>
        {snapshot.isLoading ? (
          <Loading label="统计存储…" />
        ) : snapshot.isError ? (
          <ErrorState message="存储信息加载失败" onRetry={() => void snapshot.refetch()} />
        ) : data ? (
          <div className={styles.backendGrid}>
            <article className={styles.backendCard}>
              <div className={styles.backendTop}>
                <span className={styles.backendIcon}>本</span>
                <div className={styles.backendBody}>
                  <b>实例默认工作区</b>
                  <span title={data.workspace.path}>{data.workspace.path}</span>
                </div>
                <span className={`${styles.badge} ${styles.badgeGreen}`}>已配置</span>
              </div>
              <div className={styles.backendFoot}>
                <span className={styles.backendMuted}>
                  {data.workspace.files} 个文件 · {bytes(data.workspace.bytes)}
                </span>
              </div>
            </article>
          </div>
        ) : null}
        <div className={`${styles.alert} ${styles.alertInfo}`}>{data?.note}</div>
      </section>

      <Dialog
        open={creating || editing !== null}
        onOpenChange={(open) => {
          if (!open) closeEditor();
        }}
        title={editing ? "编辑存储后端" : "添加存储后端"}
        description="保存前会真实探测；探测失败不会保存。切换专家后端只影响之后新写入的文件。"
        width={620}
        footer={(
          <>
            <Button variant="secondary" onClick={closeEditor}>取消</Button>
            <Button
              data-testid="storage-backend-save"
              loading={saving}
              onClick={() => void save()}
            >
              保存
            </Button>
          </>
        )}
      >
        <div className={styles.form}>
          <label className={styles.field}>
            <span>名称</span>
            <input
              data-testid="storage-backend-name"
              value={form.name}
              maxLength={60}
              onChange={(event) => set("name", event.target.value)}
            />
          </label>
          <label className={styles.field}>
            <span>类型</span>
            <select
              data-testid="storage-backend-kind"
              value={form.kind}
              disabled={editing !== null}
              onChange={(event) => set("kind", event.target.value as StorageBackendKind)}
            >
              <option value="local">本地目录</option>
              <option value="s3">S3 兼容（AWS S3 / OSS / COS）</option>
            </select>
          </label>

          {form.kind === "local" ? (
            <label className={styles.field}>
              <span>根目录（绝对路径）</span>
              <input
                data-testid="storage-backend-root"
                value={form.rootDir}
                placeholder="E:\\polyopus-workspaces"
                onChange={(event) => set("rootDir", event.target.value)}
              />
            </label>
          ) : (
            <>
              <label className={styles.field}>
                <span>Endpoint（可选，OSS/COS 填写）</span>
                <input
                  data-testid="storage-backend-endpoint"
                  value={form.endpoint}
                  placeholder="https://oss-cn-hangzhou.aliyuncs.com"
                  onChange={(event) => set("endpoint", event.target.value)}
                />
              </label>
              <div className={styles.storageGrid}>
                <label className={styles.field}>
                  <span>Region</span>
                  <input
                    data-testid="storage-backend-region"
                    value={form.region}
                    placeholder="us-east-1"
                    onChange={(event) => set("region", event.target.value)}
                  />
                </label>
                <label className={styles.field}>
                  <span>Bucket</span>
                  <input
                    data-testid="storage-backend-bucket"
                    value={form.bucket}
                    onChange={(event) => set("bucket", event.target.value)}
                  />
                </label>
              </div>
              <label className={styles.field}>
                <span>前缀（可选）</span>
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
                  <input
                    data-testid="storage-backend-secret"
                    type="password"
                    value={form.secretAccessKey}
                    placeholder={editing?.hasSecret ? "留空表示不修改" : ""}
                    onChange={(event) => set("secretAccessKey", event.target.value)}
                  />
                </label>
              </div>
              <label className={styles.field}>
                <span>寻址方式</span>
                <select
                  data-testid="storage-backend-force-path"
                  value={form.forcePathStyle ? "path" : "virtual"}
                  onChange={(event) => set("forcePathStyle", event.target.value === "path")}
                >
                  <option value="path">Path style（OSS/COS/MinIO 推荐）</option>
                  <option value="virtual">Virtual-hosted style</option>
                </select>
              </label>
            </>
          )}

          <label className={styles.field}>
            <span>状态</span>
            <select
              data-testid="storage-backend-status"
              value={form.status}
              onChange={(event) => set("status", event.target.value as StorageBackendStatus)}
            >
              <option value="active">可用</option>
              <option value="disabled">停用</option>
            </select>
          </label>
        </div>
      </Dialog>

      <Dialog
        open={deleting !== null}
        onOpenChange={(open) => {
          if (!open) setDeleting(null);
        }}
        title="删除存储后端"
        description="只删除绑定配置；底层目录或对象桶不会被删除。被专家引用时会被拒绝。"
        width={480}
        footer={(
          <>
            <Button variant="secondary" onClick={() => setDeleting(null)}>取消</Button>
            <Button
              variant="danger"
              data-testid="confirm-storage-backend-delete"
              loading={remove.isPending}
              onClick={() => void confirmDelete()}
            >
              删除
            </Button>
          </>
        )}
      >
        <p>确定删除「{deleting?.name}」？</p>
      </Dialog>

      <Dialog
        open={detailOpen}
        onOpenChange={setDetailOpen}
        title="实例本地数据"
        description="当前实例使用的 SQLite、数据目录、工作区与备份目录。"
        width={680}
        footer={<Button variant="secondary" onClick={() => setDetailOpen(false)}>关闭</Button>}
      >
        {data ? (
          <div className={styles.tableWrap}>
            <table className={styles.table}>
              <thead><tr><th>用途</th><th>路径</th><th style={{ textAlign: "right" }}>占用</th></tr></thead>
              <tbody>
                {([
                  ["控制面数据库", data.db.path, data.db.bytes],
                  ["数据目录", data.data.path, data.data.bytes],
                  ["工作区", data.workspace.path, data.workspace.bytes],
                  ["备份目录", data.backups.path, data.backups.bytes],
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
