/** Admin → 用户管理 · 外部身份: source_actors mapping management (D-01). */
import { apiErrorMessage } from "@/lib/api/client";

import { useMemo, useState } from "react";
import {
  Button,
  Dialog,
  Drawer,
  Empty,
  ErrorState,
  Loading,
  StatusTag,
} from "@/components/ui";
import {
  useAdminUsers,
  useCreateSourceActor,
  useDeleteSourceActor,
  useSourceActors,
  useUpdateSourceActor,
} from "@/features/admin/api";
import type { SourceActorRow } from "@/lib/api/wire";
import { adminUsersText, useAdminUsersT } from "@/lib/adminUsersI18n";
import styles from "./AdminUsers.module.css";

interface ActorForm {
  sourceKind: string;
  externalId: string;
  displayName: string;
  kind: "human" | "bot" | "system";
  linkedUserId: string;
  status: "active" | "merged" | "deleted";
}

const EMPTY_FORM: ActorForm = {
  sourceKind: "webhook",
  externalId: "",
  displayName: "",
  kind: "human",
  linkedUserId: "",
  status: "active",
};

function messageOf(error: unknown): string {
  return apiErrorMessage(error);
}

function statusLabel(status: string): string {
  if (status === "active") return adminUsersText("生效中");
  if (status === "merged") return adminUsersText("已合并");
  if (status === "deleted") return adminUsersText("已删除");
  return status;
}

function statusTone(status: string): "green" | "blue" | "neutral" {
  if (status === "active") return "green";
  if (status === "merged") return "blue";
  return "neutral";
}

function formOf(actor: SourceActorRow): ActorForm {
  return {
    sourceKind: actor.sourceKind,
    externalId: actor.externalId,
    displayName: actor.displayName ?? "",
    kind: (actor.kind === "bot" || actor.kind === "system"
      ? actor.kind
      : "human"),
    linkedUserId: actor.linkedUserId ?? "",
    status: (actor.status === "merged" || actor.status === "deleted"
      ? actor.status
      : "active"),
  };
}

export function AdminSourceActorsPanel({
  canWrite,
  onNotice,
  onError,
}: {
  canWrite: boolean;
  onNotice: (message: string) => void;
  onError: (message: string) => void;
}) {
  const ct = useAdminUsersT();
  const actorsQuery = useSourceActors();
  const usersQuery = useAdminUsers();
  const createActor = useCreateSourceActor();
  const updateActor = useUpdateSourceActor();
  const deleteActor = useDeleteSourceActor();

  const [search, setSearch] = useState("");
  const [sourceFilter, setSourceFilter] = useState("");
  const [statusFilter, setStatusFilter] = useState("");
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [editing, setEditing] = useState<SourceActorRow | null>(null);
  const [form, setForm] = useState<ActorForm>(EMPTY_FORM);
  const [pendingDelete, setPendingDelete] = useState<SourceActorRow | null>(null);

  const actors = useMemo(
    () => actorsQuery.data?.items ?? [],
    [actorsQuery.data],
  );
  const users = useMemo(
    () => usersQuery.data?.items ?? [],
    [usersQuery.data],
  );
  const sourceKinds = useMemo(
    () => Array.from(new Set([
      "feishu", "webhook", "schedule", "email", "github", "dingtalk", "wecom",
      ...actors.map((actor) => actor.sourceKind),
    ])).sort(),
    [actors],
  );
  const visible = useMemo(() => {
    const needle = search.trim().toLowerCase();
    return actors.filter((actor) => {
      if (sourceFilter && actor.sourceKind !== sourceFilter) return false;
      if (statusFilter && actor.status !== statusFilter) return false;
      if (!needle) return true;
      return [
        actor.actorId,
        actor.externalId,
        actor.displayName ?? "",
        actor.linkedUsername ?? "",
        actor.linkedDisplayName ?? "",
      ].join(" ").toLowerCase().includes(needle);
    });
  }, [actors, search, sourceFilter, statusFilter]);

  function openCreate() {
    setEditing(null);
    setForm(EMPTY_FORM);
    setDrawerOpen(true);
  }

  function openEdit(actor: SourceActorRow) {
    setEditing(actor);
    setForm(formOf(actor));
    setDrawerOpen(true);
  }

  async function save() {
    onError("");
    const sourceKind = form.sourceKind.trim().toLowerCase();
    const externalId = form.externalId.trim();
    if (!sourceKind) {
      onError(ct("来源类型不能为空"));
      return;
    }
    if (!editing && !externalId) {
      onError(ct("外部 ID 不能为空"));
      return;
    }
    const linkedUserId = form.linkedUserId || null;
    const displayName = form.displayName.trim() || null;
    try {
      if (editing) {
        await updateActor.mutateAsync({
          actorId: editing.actorId,
          linkedUserId,
          displayName,
          kind: form.kind,
          status: form.status,
        });
        onNotice(ct("已保存外部身份「{name}」", { name: displayName || editing.externalId }));
      } else {
        const created = await createActor.mutateAsync({
          sourceKind,
          externalId,
          displayName,
          kind: form.kind,
          linkedUserId,
          status: form.status,
        });
        onNotice(ct("已创建外部身份「{name}」", { name: created.displayName || created.externalId }));
      }
      setDrawerOpen(false);
    } catch (err) {
      onError(messageOf(err));
    }
  }

  function confirmDelete() {
    if (!pendingDelete) return;
    const actor = pendingDelete;
    deleteActor.mutate(actor.actorId, {
      onSuccess: () => {
        setPendingDelete(null);
        onNotice(ct("已停用外部身份「{name}」", { name: actor.displayName || actor.externalId }));
      },
      onError: (err) => onError(messageOf(err)),
    });
  }

  const busy = createActor.isPending || updateActor.isPending;

  return (
    <div className={styles.panel} data-testid="source-actors-panel">
      <div className={styles.roleLegend}>
        <b>{ct("外部身份映射")}</b>
        <span>
          {ct("通道与 Webhook 入站消息会按「来源类型 + 外部 ID」落库到")}
          <code> source_actors</code>
          {ct("；关联本地用户后，用户配额与归属按该用户计算，未关联时只走租户配额，不伪造用户。")}
        </span>
      </div>

      <div className={styles.toolbar}>
        <div className={styles.search}>
          <input
            data-testid="source-actor-search"
            placeholder={ct("搜索外部 ID、显示名或关联用户")}
            value={search}
            onChange={(event) => setSearch(event.target.value)}
          />
        </div>
        <span className={styles.count}>{ct("共 {n} 条", { n: visible.length })}</span>
        <span className={styles.spacer} />
        <select
          className={styles.filterSelect}
          aria-label={ct("按来源类型筛选")}
          data-testid="source-actor-source-filter"
          value={sourceFilter}
          onChange={(event) => setSourceFilter(event.target.value)}
        >
          <option value="">{ct("全部来源")}</option>
          {sourceKinds.map((kind) => (
            <option key={kind} value={kind}>{kind}</option>
          ))}
        </select>
        <select
          className={styles.filterSelect}
          aria-label={ct("按状态筛选")}
          data-testid="source-actor-status-filter"
          value={statusFilter}
          onChange={(event) => setStatusFilter(event.target.value)}
        >
          <option value="">{ct("全部状态")}</option>
          <option value="active">{ct("生效中")}</option>
          <option value="merged">{ct("已合并")}</option>
          <option value="deleted">{ct("已删除")}</option>
        </select>
        <Button
          size="sm"
          variant="outline"
          data-testid="source-actor-refresh"
          onClick={() => void actorsQuery.refetch()}
        >
          {ct("刷新")}
        </Button>
        <Button
          size="sm"
          data-testid="source-actor-new"
          disabled={!canWrite}
          onClick={openCreate}
        >
          ＋ {ct("新建映射")}
        </Button>
      </div>

      {actorsQuery.isLoading ? (
        <Loading label={ct("载入外部身份…")} />
      ) : actorsQuery.isError ? (
        <ErrorState
          message={ct("外部身份加载失败")}
          onRetry={() => void actorsQuery.refetch()}
        />
      ) : visible.length === 0 ? (
        <Empty
          title={actors.length === 0 ? ct("还没有外部身份映射") : ct("没有匹配的外部身份")}
          hint={actors.length === 0
            ? ct("创建映射，或在通道/Webhook 收到消息后自动出现。")
            : ct("换个关键词或筛选条件试试。")}
          action={canWrite && actors.length === 0
            ? { label: ct("新建映射"), onClick: openCreate }
            : undefined}
        />
      ) : (
        <div className={styles.tableWrap}>
          <table className={`${styles.table} ${styles.actorTable}`}>
            <thead>
              <tr>
                <th style={{ width: 260 }}>{ct("外部身份")}</th>
                <th style={{ width: 120 }}>{ct("来源")}</th>
                <th style={{ width: 150 }}>{ct("显示名")}</th>
                <th style={{ width: 180 }}>{ct("关联用户")}</th>
                <th style={{ width: 90 }}>{ct("类型")}</th>
                <th style={{ width: 100 }}>{ct("状态")}</th>
                <th style={{ width: 130, textAlign: "right" }}>{ct("操作")}</th>
              </tr>
            </thead>
            <tbody>
              {visible.map((actor) => (
                <tr key={actor.actorId} data-testid="source-actor-row">
                  <td>
                    <div className={styles.actorIdentity}>
                      <b>{actor.externalId}</b>
                      <small>{actor.actorId}</small>
                    </div>
                  </td>
                  <td><StatusTag tone="neutral">{actor.sourceKind}</StatusTag></td>
                  <td>{actor.displayName || "—"}</td>
                  <td data-testid="source-actor-linked-user">
                    {actor.linkedUserId
                      ? (
                        <>
                          <b>{actor.linkedDisplayName || actor.linkedUsername || actor.linkedUserId}</b>
                          {actor.linkedUsername
                            ? <span className={styles.muted}> @{actor.linkedUsername}</span>
                            : null}
                        </>
                      )
                      : <span className={styles.muted}>{ct("未关联")}</span>}
                  </td>
                  <td>{actor.kind}</td>
                  <td data-testid="source-actor-status">
                    <StatusTag tone={statusTone(actor.status)}>
                      {statusLabel(actor.status)}
                    </StatusTag>
                  </td>
                  <td>
                    <div className={styles.actorActions}>
                      <Button
                        size="sm"
                        variant="ghost"
                        data-testid="source-actor-edit"
                        disabled={!canWrite}
                        onClick={() => openEdit(actor)}
                      >
                        {ct("编辑")}
                      </Button>
                      <Button
                        size="sm"
                        variant="ghost"
                        data-testid="source-actor-delete"
                        disabled={!canWrite || actor.status === "deleted"}
                        onClick={() => setPendingDelete(actor)}
                      >
                        {ct("停用")}
                      </Button>
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      <Drawer
        open={drawerOpen}
        onOpenChange={setDrawerOpen}
        title={editing
          ? ct("编辑外部身份 {id}", { id: editing.externalId })
          : ct("新建外部身份映射")}
        description={ct("外部 ID 与来源类型唯一确定一个身份；关联用户后配额归属该用户。")}
        width={500}
        footer={(
          <>
            <Button variant="ghost" onClick={() => setDrawerOpen(false)}>{ct("取消")}</Button>
            <Button
              data-testid="source-actor-save"
              loading={busy}
              disabled={!canWrite}
              onClick={() => void save()}
            >
              {editing ? ct("保存") : ct("创建")}
            </Button>
          </>
        )}
      >
        <div className={styles.drawerForm}>
          <label className={styles.field}>
            <span>{ct("来源类型")}</span>
            <input
              data-testid="source-actor-source-kind"
              list="source-actor-kinds"
              disabled={Boolean(editing)}
              value={form.sourceKind}
              placeholder="feishu / webhook / schedule"
              onChange={(event) => setForm({ ...form, sourceKind: event.target.value })}
            />
            <datalist id="source-actor-kinds">
              {sourceKinds.map((kind) => <option key={kind} value={kind} />)}
            </datalist>
            <span className={styles.hint}>{ct("通道渠道填 feishu 等小写名称，Webhook 填 webhook。")}</span>
          </label>
          <label className={styles.field}>
            <span>{ct("外部 ID")}</span>
            <input
              data-testid="source-actor-external-id"
              disabled={Boolean(editing)}
              value={form.externalId}
              placeholder={ct("例如 ou_xxx 或 alice")}
              onChange={(event) => setForm({ ...form, externalId: event.target.value })}
            />
          </label>
          <label className={styles.field}>
            <span>{ct("显示名（可选）")}</span>
            <input
              data-testid="source-actor-display-name"
              maxLength={128}
              value={form.displayName}
              onChange={(event) => setForm({ ...form, displayName: event.target.value })}
            />
          </label>
          <label className={styles.field}>
            <span>{ct("身份类型")}</span>
            <select
              data-testid="source-actor-kind"
              value={form.kind}
              onChange={(event) => setForm({
                ...form,
                kind: event.target.value as ActorForm["kind"],
              })}
            >
              <option value="human">{ct("human（人类）")}</option>
              <option value="bot">{ct("bot（机器人）")}</option>
              <option value="system">{ct("system（系统）")}</option>
            </select>
          </label>
          <label className={styles.field}>
            <span>{ct("关联本地用户（可选）")}</span>
            <select
              data-testid="source-actor-linked-select"
              value={form.linkedUserId}
              onChange={(event) => setForm({ ...form, linkedUserId: event.target.value })}
            >
              <option value="">{ct("不关联（仅租户配额）")}</option>
              {users.map((user) => (
                <option key={user.userId} value={user.userId}>
                  {user.displayName} (@{user.username})
                </option>
              ))}
            </select>
          </label>
          <label className={styles.field}>
            <span>{ct("状态")}</span>
            <select
              data-testid="source-actor-status-select"
              value={form.status}
              onChange={(event) => setForm({
                ...form,
                status: event.target.value as ActorForm["status"],
              })}
            >
              <option value="active">{ct("生效中")}</option>
              <option value="merged">{ct("已合并")}</option>
              <option value="deleted">{ct("已删除")}</option>
            </select>
          </label>
        </div>
      </Drawer>

      <Dialog
        open={pendingDelete !== null}
        onOpenChange={(open) => { if (!open) setPendingDelete(null); }}
        title={ct("停用外部身份")}
        description={ct("软删除后历史消息与工单引用保留，但不再解析为关联用户或参与配额归属。")}
        width={420}
        align="top"
        footer={(
          <>
            <Button variant="secondary" onClick={() => setPendingDelete(null)}>{ct("取消")}</Button>
            <Button
              variant="danger"
              data-testid="source-actor-delete-confirm"
              loading={deleteActor.isPending}
              onClick={confirmDelete}
            >
              {ct("停用")}
            </Button>
          </>
        )}
      >
        <p>
          {ct("确定停用「{name}」？", {
            name: pendingDelete?.displayName || pendingDelete?.externalId || "",
          })}
        </p>
      </Dialog>
    </div>
  );
}
