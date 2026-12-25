import { useEffect, useState } from "react";
import { Link } from "react-router";
import { Button, Dialog, Drawer, ErrorState, Loading, StatusTag, Switch, useToastFeedback } from "@/components/ui";
import { PageShell } from "@/layouts/PageShell";
import { useT } from "@/lib/i18n";
import { useConnectivityT } from "@/lib/connectivityI18n";
import type { ChannelRouteInput, ChannelRow } from "@/lib/api/wire";
import { useCan } from "@/lib/auth/permissions";
import { useSession } from "@/lib/auth/session";
import { GroupGrantPicker } from "@/features/grants/GroupGrantPicker";
import { useAgents } from "@/features/agents/api";
import {
  useChannelRoutes,
  useChannels,
  useCreateChannel,
  useDeleteChannel,
  useProbeChannel,
  useSetChannelRoutes,
  useUpdateChannel,
} from "@/features/channels/api";
import styles from "./ChannelsPage.module.css";

interface ChannelForm {
  displayName: string;
  appId: string;
  appSecret: string;
  verificationToken: string;
  encryptKey: string;
  approvers: string;
}

const EMPTY_FORM: ChannelForm = {
  displayName: "", appId: "", appSecret: "",
  verificationToken: "", encryptKey: "", approvers: "",
};

function formOf(row: ChannelRow): ChannelForm {
  return {
    displayName: row.displayName,
    appId: row.appId ?? "",
    appSecret: "",
    verificationToken: "",
    encryptKey: "",
    approvers: row.approvers.join(", "),
  };
}

function parseApprovers(value: string): string[] {
  return value.split(/[,，\s]+/).map((item) => item.trim()).filter(Boolean);
}

const MORE_KINDS = [
  ["企业微信", "群机器人 / 应用消息", "未接入"],
  ["钉钉", "群机器人与审批", "未接入"],
  ["Telegram", "Bot API", "未接入"],
];

/** 通道页：卡片网格 + 飞书配置抽屉 (docs/52 §10). */
export function ChannelsPage() {
  const tr = useT();
  const ct = useConnectivityT();
  const canWrite = useCan("channel:write");
  const { user } = useSession();
  const userId = user?.userId ?? "";
  const canManage = (row: ChannelRow) => canWrite && row.createdBy === userId;
  const channelsQuery = useChannels();
  const createChannel = useCreateChannel();
  const updateChannel = useUpdateChannel();
  const probeChannel = useProbeChannel();
  const deleteChannel = useDeleteChannel();

  const [createOpen, setCreateOpen] = useState(false);
  const [editing, setEditing] = useState<ChannelRow | null>(null);
  const [deleting, setDeleting] = useState<ChannelRow | null>(null);
  const { setNotice, setError } = useToastFeedback();

  const items = channelsQuery.data?.items ?? [];
  const supported = channelsQuery.data?.supported ?? [];
  const adapters = channelsQuery.data?.adapters ?? [];
  const adapterNames = adapters.length
    ? adapters.map((adapter) => adapter.displayName).join(ct("、"))
    : supported.join(ct("、"));

  async function submitCreate(form: ChannelForm) {
    try {
      const created = await createChannel.mutateAsync({
        kind: "feishu",
        displayName: form.displayName.trim(),
        appId: form.appId.trim(),
        appSecret: form.appSecret,
        verificationToken: form.verificationToken || undefined,
        encryptKey: form.encryptKey || undefined,
        approvers: parseApprovers(form.approvers),
      });
      setCreateOpen(false);
      setNotice(ct("已创建飞书通道「{name}」", { name: created.displayName }));
    } catch (err) {
      setError(err instanceof Error ? err.message : ct("创建通道失败"));
    }
  }

  async function submitEdit(form: ChannelForm) {
    if (!editing) return;
    try {
      const updated = await updateChannel.mutateAsync({
        channelId: editing.channelId,
        displayName: form.displayName.trim(),
        appId: form.appId.trim() || undefined,
        appSecret: form.appSecret || undefined,
        verificationToken: form.verificationToken || undefined,
        encryptKey: form.encryptKey || undefined,
        approvers: parseApprovers(form.approvers),
      });
      setEditing(null);
      setNotice(ct("已更新通道「{name}」", { name: updated.displayName }));
    } catch (err) {
      setError(err instanceof Error ? err.message : ct("更新通道失败"));
    }
  }

  return (
    <PageShell
      title={tr("page.channels.title")}
      subtitle={tr("page.channels.subtitle")}
      actions={
        <>
          <Link to="/sources" className={styles.linkBtn}>{tr("page.sources.title")}</Link>
          <Button
            size="sm"
            data-testid="channel-new"
            disabled={!canWrite}
            onClick={() => {
              setNotice(null);
              setError(null);
              setCreateOpen(true);
            }}
          >
            {ct("＋ 新建通道")}
          </Button>
        </>
      }
    >
      <div className={styles.page}>
        <div className={styles.count} data-testid="channel-supported-summary">
          {ct("已接入")} <b>{supported.length || adapters.length}</b>
          {ct(" 个通道适配器{names}，已配置", {
            names: adapterNames ? ct("（{names}）", { names: adapterNames }) : "",
          })}{" "}
          <b>{items.length}</b>{ct(" 个")}
        </div>

        {channelsQuery.isLoading ? (
          <Loading label={ct("载入通道…")} />
        ) : channelsQuery.isError ? (
          <ErrorState message={ct("通道加载失败")} onRetry={() => void channelsQuery.refetch()} />
        ) : (
          <div className={styles.grid}>
            {items.map((row) => (
              <article key={row.channelId} className={styles.card} data-testid="channel-row">
                <header className={styles.cardHead}>
                  <span className={styles.avatar}>{ct("飞")}</span>
                  <div className={styles.identity}>
                    <b>{row.displayName}</b>
                    <span>{row.appId ?? row.kind} · {row.channelId}</span>
                  </div>
                  <StatusTag
                    tone={row.status === "active" ? "green" : row.status === "error" ? "red" : "neutral"}
                  >
                    {row.status === "active"
                      ? ct("已启用")
                      : row.status === "error" ? ct("异常") : ct("已停用")}
                  </StatusTag>
                  {row.createdBy !== userId ? (
                    <StatusTag tone="neutral">{ct("共享只读")}</StatusTag>
                  ) : null}
                </header>
                <p className={styles.desc}>
                  {ct("群消息自动建单，审批结果回传飞书。")}
                </p>
                <div className={styles.approvers} data-testid="channel-approvers-view">
                  {ct("审批人：")}
                  {row.approvers.length
                    ? row.approvers.join(ct("、"))
                    : ct("仅任务创建人")}
                </div>
                <div className={styles.url}>
                  <code>{window.location.origin}{row.webhookPath}</code>
                </div>
                {row.lastError ? <p className={styles.cardError}>{row.lastError}</p> : null}
                <div className={styles.actions}>
                  <Button
                    size="sm"
                    variant="outline"
                    data-testid="channel-edit"
                    disabled={!canManage(row)}
                    onClick={() => setEditing(row)}
                  >
                    {ct("配置")}
                  </Button>
                  <Button
                    size="sm"
                    variant="ghost"
                    loading={probeChannel.isPending}
                    disabled={!canManage(row)}
                    onClick={() => probeChannel.mutate(row.channelId, {
                      onSuccess: () => setNotice(ct("已检测「{name}」", { name: row.displayName })),
                      onError: (err) => setError(
                        err instanceof Error ? err.message : ct("检测失败"),
                      ),
                    })}
                  >
                    {ct("检测")}
                  </Button>
                  <Button
                    size="sm"
                    variant="ghost"
                    disabled={!canManage(row)}
                    onClick={() => updateChannel.mutate(
                      { channelId: row.channelId, status: row.status === "active" ? "disabled" : "active" },
                      {
                        onSuccess: () => setNotice(
                          row.status === "active"
                            ? ct("已停用「{name}」", { name: row.displayName })
                            : ct("已启用「{name}」", { name: row.displayName }),
                        ),
                        onError: (err) => setError(
                          err instanceof Error ? err.message : ct("状态更新失败"),
                        ),
                      },
                    )}
                  >
                    {row.status === "active" ? ct("停用") : ct("启用")}
                  </Button>
                  <span className={styles.spacer} />
                  <Button
                    size="sm"
                    variant="ghost"
                    className={styles.danger}
                    disabled={!canManage(row)}
                    onClick={() => setDeleting(row)}
                  >
                    {ct("删除")}
                  </Button>
                </div>
              </article>
            ))}

            <button
              type="button"
              className={styles.addCard}
              disabled={!canWrite}
              onClick={() => setCreateOpen(true)}
            >
              <span>＋</span>
              {ct("添加连接通道")}
            </button>

            {MORE_KINDS.map(([name, desc, tag]) => (
              <article
                key={name}
                className={`${styles.card} ${styles.disabledCard}`}
                data-testid="channel-unavailable-kind"
              >
                <header className={styles.cardHead}>
                  <span className={`${styles.avatar} ${styles.avatarMuted}`}>
                    {ct(name).slice(0, 1)}
                  </span>
                  <div className={styles.identity}>
                    <b>{ct(name)}</b>
                    <span>{ct(desc)}</span>
                  </div>
                  <StatusTag tone="neutral">{ct(tag)}</StatusTag>
                </header>
                <p className={styles.desc}>
                  {ct("尚未实现 ChannelAdapter，当前不可用；不会保存或启用该通道。")}
                </p>
                <div className={styles.actions}>
                  <Button size="sm" variant="ghost" disabled>{ct("暂不可用")}</Button>
                </div>
              </article>
            ))}
          </div>
        )}

      </div>

      <ChannelDrawer
        open={createOpen}
        row={null}
        pending={createChannel.isPending}
        onClose={() => setCreateOpen(false)}
        onNotice={setNotice}
        onError={setError}
        onSubmit={(form) => void submitCreate(form)}
      />
      <ChannelDrawer
        open={editing !== null}
        row={editing}
        pending={updateChannel.isPending}
        onClose={() => setEditing(null)}
        onNotice={setNotice}
        onError={setError}
        onSubmit={(form) => void submitEdit(form)}
      />

      <Dialog
        open={deleting !== null}
        onOpenChange={(open) => { if (!open) setDeleting(null); }}
        title={ct("删除飞书通道")}
        description={deleting
          ? ct("将删除「{name}」及其回调绑定。", { name: deleting.displayName })
          : undefined}
        footer={
          <>
            <Button variant="ghost" onClick={() => setDeleting(null)}>{ct("取消")}</Button>
            <Button
              variant="danger"
              data-testid="channel-delete-confirm"
              loading={deleteChannel.isPending}
              onClick={() => {
                if (!deleting) return;
                deleteChannel.mutate(deleting.channelId, {
                  onSuccess: () => {
                    setNotice(ct("已删除通道「{name}」", { name: deleting.displayName }));
                    setDeleting(null);
                  },
                  onError: (err) => setError(
                    err instanceof Error ? err.message : ct("删除失败"),
                  ),
                });
              }}
            >
              {ct("删除")}
            </Button>
          </>
        }
      >
        <p className={styles.dialogNote}>{ct("已产生的任务不受影响；回调地址立即失效。")}</p>
      </Dialog>
    </PageShell>
  );
}

function ChannelDrawer({
  open,
  row,
  pending,
  onClose,
  onNotice,
  onError,
  onSubmit,
}: {
  open: boolean;
  row: ChannelRow | null;
  pending: boolean;
  onClose: () => void;
  onNotice: (message: string) => void;
  onError: (message: string) => void;
  onSubmit: (form: ChannelForm) => void;
}) {
  const ct = useConnectivityT();
  const [form, setForm] = useState<ChannelForm>(EMPTY_FORM);
  const routesQuery = useChannelRoutes(row?.channelId ?? null);
  const saveRoutes = useSetChannelRoutes(row?.channelId ?? "");
  const agentsQuery = useAgents();
  const [routesDraft, setRoutesDraft] = useState<ChannelRouteInput[]>([]);

  // Reset the form whenever the target changes (create vs edit).
  useEffect(() => {
    if (!open) return;
    setForm(row ? formOf(row) : EMPTY_FORM);
  }, [open, row]);

  useEffect(() => {
    if (!open || !row) return;
    setRoutesDraft((routesQuery.data?.items ?? []).map((item) => ({
      priority: item.priority, matchType: item.matchType,
      pattern: item.pattern, agentId: item.agentId, enabled: item.enabled,
    })));
  }, [open, row, routesQuery.data]);

  const experts = agentsQuery.data?.items ?? [];
  const setRoute = (index: number, patch: Partial<ChannelRouteInput>) => {
    setRoutesDraft((current) => current.map((item, i) => (
      i === index ? { ...item, ...patch } : item
    )));
  };

  const set = (field: keyof ChannelForm, value: string) =>
    setForm((current) => ({ ...current, [field]: value }));

  return (
    <Drawer
      open={open}
      onOpenChange={(next) => { if (!next) onClose(); }}
      title={row ? ct("编辑飞书通道") : ct("添加飞书通道")}
      description={ct("凭据加密保存且只写不读；回调地址由系统生成。")}
      width={560}
      footer={
        <>
          <Button variant="ghost" onClick={onClose}>{ct("取消")}</Button>
          <Button
            data-testid={row ? "channel-edit-save" : "channel-create"}
            loading={pending}
            disabled={!form.displayName.trim() || !form.appId.trim() || (!row && !form.appSecret)}
            onClick={() => onSubmit(form)}
          >
            {row ? ct("保存") : ct("创建通道")}
          </Button>
        </>
      }
    >
      <div className={styles.form}>
        <div className={styles.steps}>
          <span>{ct("1 创建飞书应用")}</span>
          <span>{ct("2 填写凭据")}</span>
          <span>{ct("3 检测连接")}</span>
        </div>

        <section className={styles.section}>
          <h3>{ct("应用凭据")}</h3>
          <label className={styles.field}>
            {ct("显示名称 *")}
            <input
              data-testid={row ? "channel-edit-name" : "channel-name"}
              value={form.displayName}
              onChange={(event) => set("displayName", event.target.value)}
              placeholder={ct("例如：研发发布群")}
            />
          </label>
          <label className={styles.field}>
            App ID *
            <input
              data-testid={row ? "channel-edit-app-id" : "channel-app-id"}
              value={form.appId}
              onChange={(event) => set("appId", event.target.value)}
              placeholder="cli_xxx"
            />
          </label>
          <label className={styles.field}>
            App Secret {row ? "" : "*"}
            <input
              data-testid={row ? "channel-edit-app-secret" : "channel-app-secret"}
              type="password"
              value={form.appSecret}
              onChange={(event) => set("appSecret", event.target.value)}
              placeholder={row?.credentialsSet.appSecret
                ? ct("已配置，留空保持不变")
                : ct("必填")}
            />
          </label>
          {row?.credentialsSet.appSecret ? (
            <p className={styles.hint}>
              {ct("App Secret 等凭据已配置，留空保持不变。")}
            </p>
          ) : null}
          <label className={styles.field}>
            Verification Token
            <input
              data-testid={row ? "channel-edit-verification" : "channel-verification"}
              value={form.verificationToken}
              onChange={(event) => set("verificationToken", event.target.value)}
              placeholder={row?.credentialsSet.verificationToken
                ? ct("已配置，留空保持不变")
                : ""}
            />
          </label>
          <label className={styles.field}>
            Encrypt Key
            <input
              data-testid={row ? "channel-edit-encrypt" : "channel-encrypt"}
              value={form.encryptKey}
              onChange={(event) => set("encryptKey", event.target.value)}
              placeholder={row?.credentialsSet.encryptKey
                ? ct("已配置，留空保持不变")
                : ""}
            />
          </label>
          <label className={styles.field}>
            {ct("审批人（逗号分隔）")}
            <input
              data-testid={row ? "channel-edit-approvers" : "channel-approvers"}
              value={form.approvers}
              onChange={(event) => set("approvers", event.target.value)}
              placeholder="ou_bob, ou_carol"
            />
          </label>
        </section>

        {row ? (
          <section className={styles.section}>
            <h3>{ct("专家路由")}</h3>
            <p className={styles.hint}>
              {ct("按命令 / @mention / 关键词 / 发送者把同一通道路由到不同专家；普通消息沿用当前专家，显式切换会新建执行线程。")}
            </p>
            {routesQuery.isLoading ? <Loading label={ct("载入路由规则…")} /> : (
              <>
                {routesDraft.length === 0 ? (
                  <p className={styles.hint}>
                    {ct("未配置规则：消息按通道当前绑定的专家处理。")}
                  </p>
                ) : null}
                {routesDraft.map((item, index) => (
                  <div className={styles.inline} key={`${index}-${item.matchType}`}>
                    <select
                      value={item.matchType}
                      data-testid="channel-route-type"
                      onChange={(event) => setRoute(index, {
                        matchType: event.target.value as ChannelRouteInput["matchType"],
                      })}
                    >
                      <option value="command">{ct("命令")}</option>
                      <option value="mention">@mention</option>
                      <option value="keyword">{ct("关键词")}</option>
                      <option value="sender">{ct("发送者")}</option>
                      <option value="default">{ct("兜底")}</option>
                    </select>
                    <input
                      data-testid="channel-route-pattern"
                      placeholder={item.matchType === "command" ? "/review"
                        : item.matchType === "mention" ? ct("数据专家")
                          : item.matchType === "default" ? ct("（兜底无需填写）")
                            : ct("关键词")}
                      disabled={item.matchType === "default"}
                      value={item.pattern ?? ""}
                      onChange={(event) => setRoute(index, { pattern: event.target.value })}
                    />
                    <select
                      value={item.agentId}
                      data-testid="channel-route-agent"
                      onChange={(event) => setRoute(index, { agentId: event.target.value })}
                    >
                      {experts.map((agent) => (
                        <option key={agent.agentId} value={agent.agentId}>
                          {agent.name}
                        </option>
                      ))}
                    </select>
                    <input
                      type="number"
                      min={0}
                      title={ct("优先级（越小越先）")}
                      value={item.priority ?? 100}
                      style={{ width: 72 }}
                      onChange={(event) => setRoute(index, {
                        priority: Number(event.target.value) || 0,
                      })}
                    />
                    <Button
                      size="sm"
                      variant="ghost"
                      onClick={() => setRoutesDraft((current) =>
                        current.filter((_, i) => i !== index))}
                    >
                      {ct("删除")}
                    </Button>
                  </div>
                ))}
                <div className={styles.inline}>
                  <Button
                    size="sm"
                    variant="outline"
                    data-testid="channel-route-add"
                    disabled={experts.length === 0}
                    onClick={() => setRoutesDraft((current) => [...current, {
                      priority: 100 + current.length,
                      matchType: "keyword",
                      pattern: "",
                      agentId: experts[0]?.agentId ?? "",
                      enabled: true,
                    }])}
                  >
                    {ct("添加规则")}
                  </Button>
                  <Button
                    size="sm"
                    data-testid="channel-route-save"
                    loading={saveRoutes.isPending}
                    disabled={routesDraft.some((item) => (
                      !item.agentId
                      || (item.matchType !== "default" && !(item.pattern ?? "").trim())
                    ))}
                    onClick={() => saveRoutes.mutate(routesDraft, {
                      onSuccess: () => onNotice(ct("路由规则已保存")),
                      onError: (err) => onError(
                        err instanceof Error ? err.message : ct("保存路由失败"),
                      ),
                    })}
                  >
                    {ct("保存路由")}
                  </Button>
                </div>
              </>
            )}
          </section>
        ) : null}

        <section className={styles.section}>
          <h3>{ct("通道设置")}</h3>
          <label className={styles.field}>
            {ct("回复方式")}
            <select disabled title={ct("回复方式随 v1.1 接入")}>
              <option>{ct("仅最终回复")}</option>
            </select>
          </label>
          <div className={styles.inline}>
            <span>{ct("显示思考过程")}</span>
            <Switch
              checked={false}
              disabled
              label={ct("显示思考过程（v1.1）")}
              onChange={() => undefined}
            />
          </div>
          <div className={styles.inline}>
            <span>{ct("显示工具调用提示")}</span>
            <Switch
              checked={false}
              disabled
              label={ct("显示工具调用提示（v1.1）")}
              onChange={() => undefined}
            />
          </div>
          <p className={styles.hint}>
            {ct("这些设置依赖通道配置字段，随 v1.1 接入；当前只保存凭据与审批人。")}
          </p>
        </section>

        <GroupGrantPicker
          resourceType="channel"
          resourceKey={row?.channelId ?? null}
          canEdit={row !== null}
          onNotice={onNotice}
          onError={onError}
        />
      </div>
    </Drawer>
  );
}
