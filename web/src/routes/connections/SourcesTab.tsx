/**
 * Connections → Sources (V05-20). v0.5 only exposes webhook and schedule
 * sources; the secret is rendered once, immediately after creation, and is
 * never read back from the API.
 */

import { useState } from "react";
import { Button, Dialog, Drawer, Empty, ErrorState, Loading, useToastFeedback } from "@/components/ui";
import { useCan } from "@/lib/auth/permissions";
import { useSession } from "@/lib/auth/session";
import { GroupGrantPicker } from "@/features/grants/GroupGrantPicker";
import {
  useChannels,
  useCreateChannel,
  useDeleteChannel,
  useProbeChannel,
  useUpdateChannel,
} from "@/features/channels/api";
import {
  sendTestWebhook,
  useCreateCronJob,
  useCreateSource,
  useCronJobs,
  useDeleteCronJob,
  useDeleteSource,
  useSources,
  useTestReply,
  useToggleCronJob,
  useToggleSource,
} from "@/features/sources/api";
import type { ChannelRow, SourceView } from "@/lib/api/wire";
import styles from "./SourcesTab.module.css";

function messageOf(error: unknown): string {
  return error instanceof Error ? error.message : "操作失败";
}

function parseApprovers(value: string): string[] {
  return value.split(/[,，\s]+/).map((item) => item.trim()).filter(Boolean);
}

function fmtTime(ts: number | null): string {
  if (!ts) return "—";
  return new Date(ts * 1000).toLocaleString();
}

type PendingDelete =
  | { kind: "source"; id: string; name: string }
  | { kind: "cron"; id: string; name: string }
  | null;

export function SourcesTab({ mode = "all" }: { mode?: "all" | "sources" }) {
  const { user } = useSession();
  const userId = user?.userId ?? "";
  const canChannels = useCan("channel:read");
  const canSourceWrite = useCan("source:write");
  const canChannelWrite = useCan("channel:write");
  const canCronWrite = useCan("cron:write");
  const sourcesQuery = useSources();
  const jobsQuery = useCronJobs();
  const createSource = useCreateSource();
  const toggleSource = useToggleSource();
  const deleteSource = useDeleteSource();
  const testReply = useTestReply();
  const createJob = useCreateCronJob();
  const toggleJob = useToggleCronJob();
  const deleteJob = useDeleteCronJob();
  const channelsQuery = useChannels(canChannels);
  const createChannel = useCreateChannel();
  const updateChannel = useUpdateChannel();
  const probeChannel = useProbeChannel();
  const deleteChannel = useDeleteChannel();

  const [channelOpen, setChannelOpen] = useState(false);
  const [channelForm, setChannelForm] = useState({
    displayName: "", appId: "", appSecret: "", verificationToken: "",
    encryptKey: "", approvers: "",
  });
  const [editingChannel, setEditingChannel] = useState<ChannelRow | null>(null);
  const [editForm, setEditForm] = useState({
    displayName: "", appId: "", appSecret: "", verificationToken: "",
    encryptKey: "", approvers: "",
  });
  const [pendingChannelDelete, setPendingChannelDelete] = useState<ChannelRow | null>(null);

  const [name, setName] = useState("");
  const [actor, setActor] = useState("alice");
  const [pattern, setPattern] = useState("/polyopus");
  const [callbackUrl, setCallbackUrl] = useState("");
  const [generateSecret, setGenerateSecret] = useState(false);
  const [replyStyle, setReplyStyle] = useState<"structured" | "full">("structured");
  const [secretNotice, setSecretNotice] = useState<{ name: string; secret: string } | null>(null);
  const { setNotice, setError } = useToastFeedback();
  const [pendingDelete, setPendingDelete] = useState<PendingDelete>(null);
  const [shareTarget, setShareTarget] = useState<
    { kind: "source" | "cron_job"; id: string; name: string } | null
  >(null);

  const [jobName, setJobName] = useState("");
  const [jobSchedule, setJobSchedule] = useState("cron:0 9 * * *");
  const [jobTimezone, setJobTimezone] = useState("Asia/Shanghai");
  const [jobText, setJobText] = useState("/polyopus 定时任务");

  const webhookSources = (sourcesQuery.data?.items ?? []).filter(
    (source) => source.kind !== "schedule"
      && !source.kind.startsWith("channel_"),
  );
  const jobs = jobsQuery.data?.items ?? [];
  const sourceRows = webhookSources.map((source) => ({
    source,
    readOnly: Boolean(source.createdBy && source.createdBy !== userId),
    owner: !source.createdBy || source.createdBy === userId,
  }));
  const jobRows = jobs.map((job) => ({
    job,
    readOnly: Boolean(job.createdBy && job.createdBy !== userId),
    owner: !job.createdBy || job.createdBy === userId,
  }));

  function resetError() {
    setError(null);
  }

  async function submitWebhook(event: React.FormEvent) {
    event.preventDefault();
    resetError();
    setNotice(null);
    try {
      const created = await createSource.mutateAsync({
        name: name.trim(),
        allowActors: actor.trim() ? [actor.trim()] : [],
        explicitPatterns: pattern.trim() ? [pattern.trim()] : [],
        defaultScope: ["workspace:default", "fs:write"],
        callbackUrl: callbackUrl.trim() || undefined,
        generateSecret,
        replyStyle,
      });
      setSecretNotice(
        created.secret ? { name: created.name, secret: created.secret } : null,
      );
      setNotice(`已创建来源「${created.name}」`);
      setName("");
      setCallbackUrl("");
      setGenerateSecret(false);
    } catch (err) {
      setError(messageOf(err));
    }
  }

  async function submitSchedule(event: React.FormEvent) {
    event.preventDefault();
    resetError();
    setNotice(null);
    try {
      const job = await createJob.mutateAsync({
        name: jobName.trim(),
        schedule: jobSchedule.trim(),
        timezone: jobTimezone.trim(),
        text: jobText.trim(),
      });
      setNotice(`已创建定时任务「${job.name}」，下次 ${fmtTime(job.nextRunAt)}`);
      setJobName("");
    } catch (err) {
      setError(messageOf(err));
    }
  }

  async function fireTest(source: SourceView) {
    resetError();
    try {
      const ticketId = await sendTestWebhook(source);
      setNotice(ticketId ? `已触发任务 ${ticketId}` : "已发送 webhook");
    } catch (err) {
      setError(messageOf(err));
    }
  }

  async function probeCallback(source: SourceView) {
    resetError();
    try {
      const result = await testReply.mutateAsync(source.sourceId);
      if (result.delivered) {
        setNotice(`回调成功（HTTP ${result.statusCode ?? 200}）`);
      } else {
        setError(`回调失败：${result.error ?? `HTTP ${result.statusCode ?? "?"}`}`);
      }
    } catch (err) {
      setError(messageOf(err));
    }
  }

  async function submitChannel(event: React.FormEvent) {
    event.preventDefault();
    resetError();
    setNotice(null);
    try {
      const created = await createChannel.mutateAsync({
        kind: "feishu",
        displayName: channelForm.displayName.trim(),
        appId: channelForm.appId.trim(),
        appSecret: channelForm.appSecret,
        verificationToken: channelForm.verificationToken.trim() || undefined,
        encryptKey: channelForm.encryptKey.trim() || undefined,
        approvers: parseApprovers(channelForm.approvers),
      });
      setNotice(`已创建飞书通道「${created.displayName}」`);
      setChannelForm({
        displayName: "", appId: "", appSecret: "",
        verificationToken: "", encryptKey: "", approvers: "",
      });
      setChannelOpen(false);
    } catch (err) {
      setError(messageOf(err));
    }
  }

  function startEditChannel(row: ChannelRow) {
    setEditingChannel(row);
    setEditForm({
      displayName: row.displayName,
      appId: row.appId ?? "",
      appSecret: "",
      verificationToken: "",
      encryptKey: "",
      approvers: row.approvers.join(", "),
    });
    setNotice(null);
    setError(null);
  }

  async function submitEditChannel(event: React.FormEvent) {
    event.preventDefault();
    if (!editingChannel) return;
    resetError();
    setNotice(null);
    try {
      const updated = await updateChannel.mutateAsync({
        channelId: editingChannel.channelId,
        displayName: editForm.displayName.trim(),
        appId: editForm.appId.trim() || undefined,
        approvers: parseApprovers(editForm.approvers),
        // 凭证留空表示保持原值，只有填写才覆盖
        ...(editForm.appSecret ? { appSecret: editForm.appSecret } : {}),
        ...(editForm.verificationToken
          ? { verificationToken: editForm.verificationToken }
          : {}),
        ...(editForm.encryptKey ? { encryptKey: editForm.encryptKey } : {}),
      });
      setNotice(`已更新通道「${updated.displayName}」`);
      setEditingChannel(null);
    } catch (err) {
      setError(messageOf(err));
    }
  }

  async function toggleChannel(row: ChannelRow) {
    resetError();
    try {
      await updateChannel.mutateAsync({
        channelId: row.channelId,
        status: row.status === "active" ? "disabled" : "active",
      });
      setNotice(row.status === "active" ? "通道已停用" : "通道已启用");
    } catch (err) {
      setError(messageOf(err));
    }
  }

  function probeChannelRow(row: ChannelRow) {
    resetError();
    probeChannel.mutate(row.channelId, {
      onSuccess: (result) =>
        result.ok
          ? setNotice(`${row.displayName} 授权正常`)
          : setError(`${row.displayName}: ${result.error ?? "授权失败"}`),
      onError: (err) => setError(messageOf(err)),
    });
  }

  function copyWebhook(row: ChannelRow) {
    const url = `${window.location.origin}${row.webhookPath}`;
    if (!navigator.clipboard) {
      setNotice(url);
      return;
    }
    void navigator.clipboard.writeText(url)
      .then(() => setNotice("回调地址已复制"))
      .catch(() => setNotice(url));
  }

  function confirmDelete() {
    if (!pendingDelete) return;
    const action = pendingDelete;
    setPendingDelete(null);
    if (action.kind === "source") {
      deleteSource.mutate(action.id, {
        onSuccess: () => setNotice(`已删除来源「${action.name}」`),
        onError: (err) => setError(messageOf(err)),
      });
    } else {
      deleteJob.mutate(action.id, {
        onSuccess: () => setNotice(`已删除定时任务「${action.name}」`),
        onError: (err) => setError(messageOf(err)),
      });
    }
  }

  return (
    <div className={styles.page}>
        {secretNotice ? (
          <div className={styles.secret} data-testid="source-secret-once">
            <strong>密钥只显示一次</strong>
            <span>{secretNotice.name}</span>
            <code>{secretNotice.secret}</code>
            <Button size="sm" variant="secondary" onClick={() => setSecretNotice(null)}>
              我已保存
            </Button>
          </div>
        ) : null}
        {mode !== "sources" && canChannels ? (
        <section className={styles.panel} data-testid="channel-panel">
          <div className={styles.panelHead}>
            <h2>飞书通道</h2>
            <span className={styles.hint}>
              飞书消息进入 Gate 建单；回执地址与会话能力见各通道。
            </span>
            <span className={styles.spacer} />
            <Button
              size="sm"
              data-testid="channel-new"
              disabled={!canChannelWrite}
              onClick={() => {
                setChannelOpen(true);
                setNotice(null);
                setError(null);
              }}
            >
              ＋ 添加飞书通道
            </Button>
          </div>
          {channelsQuery.isLoading ? (
            <Loading label="载入通道…" />
          ) : channelsQuery.isError ? (
            <ErrorState
              message="通道加载失败"
              onRetry={() => void channelsQuery.refetch()}
            />
          ) : (channelsQuery.data?.items ?? []).length === 0 ? (
            <Empty
              title="还没有飞书通道"
              hint="添加飞书应用后，群消息会自动进入任务中心，审批结果可回到飞书。"
              action={{ label: "添加飞书通道", onClick: () => setChannelOpen(true) }}
            />
          ) : (
            <div className={styles.channelGrid}>
              {(channelsQuery.data?.items ?? []).map((row) => (
                <article key={row.channelId} className={styles.channelCard} data-testid="channel-row">
                  <div className={styles.channelHead}>
                    <span className={styles.channelAvatar}>飞</span>
                    <div>
                      <b>{row.displayName}</b>
                      <span>{row.appId ?? row.kind} · {row.channelId}</span>
                    </div>
                    <span className={`${styles.channelTag} ${
                      row.status === "active" ? styles.channelOk
                        : row.status === "error" ? styles.channelBad : styles.channelIdle
                    }`}>
                      {row.status === "active" ? "已启用"
                        : row.status === "error" ? "异常" : "已停用"}
                    </span>
                  </div>
                  <div className={styles.channelMeta} data-testid="channel-approvers-view">
                    审批人：
                    {row.approvers.length > 0
                      ? row.approvers.join("、")
                      : "仅任务创建人"}
                  </div>
                  <div className={styles.channelUrl}>
                    <code title={`${window.location.origin}${row.webhookPath}`}>
                      {window.location.origin}{row.webhookPath}
                    </code>
                    <Button size="sm" variant="ghost" onClick={() => copyWebhook(row)}>
                      复制
                    </Button>
                  </div>
                  {row.lastError ? <p className={styles.channelError}>{row.lastError}</p> : null}
                  <div className={styles.channelActions}>
                    <Button
                      size="sm"
                      variant="outline"
                      data-testid="channel-edit"
                      onClick={() => startEditChannel(row)}
                    >
                      编辑
                    </Button>
                    <Button
                      size="sm"
                      variant="outline"
                      loading={probeChannel.isPending}
                      onClick={() => probeChannelRow(row)}
                    >
                      探测
                    </Button>
                    <Button size="sm" variant="ghost" onClick={() => void toggleChannel(row)}>
                      {row.status === "active" ? "停用" : "启用"}
                    </Button>
                    <span className={styles.spacer} />
                    <Button
                      size="sm"
                      variant="ghost"
                      className={styles.dangerText}
                      onClick={() => setPendingChannelDelete(row)}
                    >
                      删除
                    </Button>
                  </div>
                </article>
              ))}
            </div>
          )}
        </section>
        ) : null}

        <section className={styles.panel}>
          <div className={styles.panelHead}>
            <h2>Webhook 来源</h2>
            <span className={styles.hint}>
              外部系统向此地址推送事件；Gate 通过后自动建单，密钥只在创建时显示一次。
            </span>
          </div>
          <form className={styles.form} onSubmit={(event) => void submitWebhook(event)}>
            <label>
              名称
              <input
                data-testid="source-name-input"
                required
                value={name}
                onChange={(event) => setName(event.target.value)}
                placeholder="CI 通知"
              />
            </label>
            <label>
              允许 actor
              <input
                data-testid="source-actor-input"
                value={actor}
                onChange={(event) => setActor(event.target.value)}
                placeholder="alice"
              />
            </label>
            <label>
              显式触发模式
              <input
                data-testid="source-pattern-input"
                value={pattern}
                onChange={(event) => setPattern(event.target.value)}
                placeholder="/polyopus"
              />
            </label>
            <label>
              回调 URL（可选）
              <input
                data-testid="source-callback-input"
                value={callbackUrl}
                onChange={(event) => setCallbackUrl(event.target.value)}
                placeholder="https://example.com/hook"
              />
            </label>
            <label>
              回复风格
              <select
                value={replyStyle}
                onChange={(event) => setReplyStyle(event.target.value as "structured" | "full")}
              >
                <option value="structured">structured（webhook JSON）</option>
                <option value="full">full（Web Markdown）</option>
              </select>
            </label>
            <label className={styles.check}>
              <input
                data-testid="source-secret-checkbox"
                type="checkbox"
                checked={generateSecret}
                onChange={(event) => setGenerateSecret(event.target.checked)}
              />
              生成签名 secret
            </label>
            <Button
              type="submit"
              data-testid="source-create-submit"
              loading={createSource.isPending}
              disabled={!canSourceWrite}
            >
              创建来源
            </Button>
          </form>

          {sourcesQuery.isLoading ? (
            <Loading label="载入来源…" />
          ) : sourcesQuery.isError ? (
            <ErrorState message="来源加载失败" onRetry={() => void sourcesQuery.refetch()} />
          ) : webhookSources.length === 0 ? (
            <Empty title="还没有 webhook 来源" hint="填上面的表单创建第一个来源。" />
          ) : (
            <ul className={styles.rows}>
              {sourceRows.map(({ source, readOnly, owner }) => (
                <li key={source.sourceId} className={styles.row} data-testid="source-row">
                  <div className={styles.rowMain}>
                    <div className={styles.rowTitle}>
                      <span className={styles.badge}>webhook</span>
                      <strong>{source.name}</strong>
                      <span className={styles.status}>{source.status}</span>
                      {readOnly ? (
                        <span
                          className={styles.readonlyTag}
                          data-testid="source-readonly-tag"
                        >
                          共享只读
                        </span>
                      ) : null}
                    </div>
                    <div className={styles.meta}>
                      <code>{source.sourceId}</code>
                      {source.callbackUrl ? <span>回调 {source.callbackUrl}</span> : null}
                      <span>actors: {(source.allowActors ?? []).join(", ") || "—"}</span>
                    </div>
                  </div>
                  <div className={styles.actions}>
                    <Button
                      size="sm"
                      variant="secondary"
                      data-testid="source-test-webhook"
                      disabled={!canSourceWrite || !owner}
                      onClick={() => void fireTest(source)}
                    >
                      发测试事件
                    </Button>
                    {source.callbackUrl ? (
                      <Button
                        size="sm"
                        variant="secondary"
                        loading={testReply.isPending}
                        disabled={!canSourceWrite || !owner}
                        onClick={() => void probeCallback(source)}
                      >
                        测试回调
                      </Button>
                    ) : null}
                    <Button
                      size="sm"
                      variant="ghost"
                      data-testid="source-toggle"
                      loading={toggleSource.isPending}
                      disabled={!canSourceWrite || !owner}
                      onClick={() => toggleSource.mutate(source, {
                        onSuccess: () => setNotice(
                          source.status === "active" ? "来源已暂停" : "来源已恢复",
                        ),
                        onError: (err) => setError(messageOf(err)),
                      })}
                    >
                      {source.status === "active" ? "暂停" : "恢复"}
                    </Button>
                    {owner ? (
                      <Button
                        size="sm"
                        variant="ghost"
                        data-testid="source-share"
                        onClick={() => setShareTarget({
                          kind: "source",
                          id: source.sourceId,
                          name: source.name,
                        })}
                      >
                        共享
                      </Button>
                    ) : null}
                    <Button
                      size="sm"
                      variant="ghost"
                      className={styles.dangerText}
                      data-testid="source-delete"
                      disabled={!canSourceWrite || !owner}
                      onClick={() =>
                        setPendingDelete({ kind: "source", id: source.sourceId, name: source.name })
                      }
                    >
                      删除
                    </Button>
                  </div>
                </li>
              ))}
            </ul>
          )}
        </section>

        <section className={styles.panel}>
          <div className={styles.panelHead}>
            <h2>定时任务</h2>
            <span className={styles.hint}>
              cron/interval/once 走同一个 intake 管线；时区显式。
            </span>
          </div>
          <form className={styles.form} onSubmit={(event) => void submitSchedule(event)}>
            <label>
              名称
              <input
                data-testid="schedule-name-input"
                required
                value={jobName}
                onChange={(event) => setJobName(event.target.value)}
                placeholder="每日巡检"
              />
            </label>
            <label>
              Schedule
              <input
                data-testid="schedule-spec-input"
                required
                value={jobSchedule}
                onChange={(event) => setJobSchedule(event.target.value)}
                placeholder="cron:0 9 * * * / interval:300 / once:..."
              />
            </label>
            <label>
              时区
              <input
                data-testid="schedule-timezone-input"
                required
                value={jobTimezone}
                onChange={(event) => setJobTimezone(event.target.value)}
              />
            </label>
            <label>
              触发文本
              <input
                data-testid="schedule-text-input"
                value={jobText}
                onChange={(event) => setJobText(event.target.value)}
              />
            </label>
            <Button
              type="submit"
              data-testid="schedule-create-submit"
              loading={createJob.isPending}
              disabled={!canCronWrite}
            >
              创建定时任务
            </Button>
          </form>

          {jobsQuery.isLoading ? (
            <Loading label="载入定时任务…" />
          ) : jobsQuery.isError ? (
            <ErrorState message="定时任务加载失败" onRetry={() => void jobsQuery.refetch()} />
          ) : jobs.length === 0 ? (
            <Empty title="还没有定时任务" hint="用 cron/interval/once 创建第一个。" />
          ) : (
            <ul className={styles.rows}>
              {jobRows.map(({ job, readOnly, owner }) => (
                <li key={job.cronJobId} className={styles.row} data-testid="cron-row">
                  <div className={styles.rowMain}>
                    <div className={styles.rowTitle}>
                      <span className={styles.badge}>schedule</span>
                      <strong>{job.name}</strong>
                      <span className={styles.status}>{job.enabled ? "active" : "paused"}</span>
                      {readOnly ? (
                        <span
                          className={styles.readonlyTag}
                          data-testid="cron-readonly-tag"
                        >
                          共享只读
                        </span>
                      ) : null}
                    </div>
                    <div className={styles.meta}>
                      <code>{job.schedule}</code>
                      <span>{job.timezone}</span>
                      <span>下次 {fmtTime(job.nextRunAt)}</span>
                    </div>
                  </div>
                  <div className={styles.actions}>
                    <Button
                      size="sm"
                      variant="ghost"
                      data-testid="cron-toggle"
                      loading={toggleJob.isPending}
                      disabled={!canCronWrite || !owner}
                      onClick={() => toggleJob.mutate(job, {
                        onSuccess: () => setNotice(
                          job.enabled ? "定时任务已暂停" : "定时任务已启用",
                        ),
                        onError: (err) => setError(messageOf(err)),
                      })}
                    >
                      {job.enabled ? "暂停" : "启用"}
                    </Button>
                    {owner ? (
                      <Button
                        size="sm"
                        variant="ghost"
                        data-testid="source-cron-share"
                        onClick={() => setShareTarget({
                          kind: "cron_job",
                          id: job.cronJobId,
                          name: job.name,
                        })}
                      >
                        共享
                      </Button>
                    ) : null}
                    <Button
                      size="sm"
                      variant="ghost"
                      className={styles.dangerText}
                      data-testid="cron-delete"
                      disabled={!canCronWrite || !owner}
                      onClick={() =>
                        setPendingDelete({ kind: "cron", id: job.cronJobId, name: job.name })
                      }
                    >
                      删除
                    </Button>
                  </div>
                </li>
              ))}
            </ul>
          )}
        </section>

      <Dialog
        open={channelOpen}
        onOpenChange={setChannelOpen}
        title="添加飞书通道"
        description="凭证加密保存且只写不读；回调地址由系统生成。"
        width={560}
        footer={
          <>
            <Button variant="secondary" onClick={() => setChannelOpen(false)}>取消</Button>
            <Button
              type="submit"
              form="channel-create-form"
              data-testid="channel-create"
              loading={createChannel.isPending}
            >
              添加
            </Button>
          </>
        }
      >
        <form id="channel-create-form" className={styles.form} onSubmit={(event) => void submitChannel(event)}>
          <label>
            显示名称
            <input
              data-testid="channel-name"
              required
              value={channelForm.displayName}
              onChange={(event) => setChannelForm({ ...channelForm, displayName: event.target.value })}
              placeholder="研发群飞书"
            />
          </label>
          <label>
            App ID
            <input
              data-testid="channel-app-id"
              required
              value={channelForm.appId}
              onChange={(event) => setChannelForm({ ...channelForm, appId: event.target.value })}
              placeholder="cli_xxx"
            />
          </label>
          <label>
            App Secret
            <input
              data-testid="channel-app-secret"
              required
              type="password"
              autoComplete="new-password"
              data-lpignore="true"
              data-1p-ignore="true"
              value={channelForm.appSecret}
              onChange={(event) => setChannelForm({ ...channelForm, appSecret: event.target.value })}
            />
          </label>
          <label>
            Verification Token（可选）
            <input
              data-testid="channel-verification"
              autoComplete="off"
              data-lpignore="true"
              data-1p-ignore="true"
              value={channelForm.verificationToken}
              onChange={(event) => setChannelForm({ ...channelForm, verificationToken: event.target.value })}
            />
          </label>
          <label>
            Encrypt Key（可选，飞书开启加密回调时填写）
            <input
              data-testid="channel-encrypt-key"
              type="password"
              autoComplete="new-password"
              data-lpignore="true"
              data-1p-ignore="true"
              value={channelForm.encryptKey}
              onChange={(event) => setChannelForm({ ...channelForm, encryptKey: event.target.value })}
            />
          </label>
          <label>
            审批人 open_id（可选，逗号分隔）
            <input
              data-testid="channel-approvers"
              value={channelForm.approvers}
              onChange={(event) => setChannelForm({ ...channelForm, approvers: event.target.value })}
              placeholder="ou_xxx, ou_yyy；留空则仅任务创建人可审批"
            />
          </label>
        </form>
      </Dialog>

      <Dialog
        open={editingChannel !== null}
        onOpenChange={(open) => { if (!open) setEditingChannel(null); }}
        title="编辑飞书通道"
        description="凭证加密保存且只写不读；留空的凭证字段保持原值。"
        width={560}
        footer={
          <>
            <Button variant="secondary" onClick={() => setEditingChannel(null)}>取消</Button>
            <Button
              type="submit"
              form="channel-edit-form"
              data-testid="channel-edit-save"
              loading={updateChannel.isPending}
            >
              保存
            </Button>
          </>
        }
      >
        <form
          id="channel-edit-form"
          className={styles.form}
          onSubmit={(event) => void submitEditChannel(event)}
        >
          <label>
            显示名称
            <input
              data-testid="channel-edit-name"
              required
              value={editForm.displayName}
              onChange={(event) => setEditForm({ ...editForm, displayName: event.target.value })}
            />
          </label>
          <label>
            App ID
            <input
              data-testid="channel-edit-app-id"
              value={editForm.appId}
              onChange={(event) => setEditForm({ ...editForm, appId: event.target.value })}
              placeholder="cli_xxx"
            />
          </label>
          <label>
            {editingChannel?.credentialsSet?.appSecret
              ? "App Secret（已配置，留空保持不变）"
              : "App Secret（未配置）"}
            <input
              data-testid="channel-edit-app-secret"
              type="password"
              autoComplete="new-password"
              data-lpignore="true"
              data-1p-ignore="true"
              value={editForm.appSecret}
              onChange={(event) => setEditForm({ ...editForm, appSecret: event.target.value })}
              placeholder={
                editingChannel?.credentialsSet?.appSecret ? "已配置，留空保持不变" : "未配置"
              }
            />
          </label>
          <label>
            {editingChannel?.credentialsSet?.verificationToken
              ? "Verification Token（已配置，留空保持不变）"
              : "Verification Token（未配置）"}
            <input
              data-testid="channel-edit-verification"
              autoComplete="off"
              data-lpignore="true"
              data-1p-ignore="true"
              value={editForm.verificationToken}
              onChange={(event) => setEditForm({ ...editForm, verificationToken: event.target.value })}
              placeholder={
                editingChannel?.credentialsSet?.verificationToken
                  ? "已配置，留空保持不变"
                  : "未配置"
              }
            />
          </label>
          <label>
            {editingChannel?.credentialsSet?.encryptKey
              ? "Encrypt Key（已配置，留空保持不变）"
              : "Encrypt Key（未配置，按明文校验）"}
            <input
              data-testid="channel-edit-encrypt-key"
              type="password"
              autoComplete="new-password"
              data-lpignore="true"
              data-1p-ignore="true"
              value={editForm.encryptKey}
              onChange={(event) => setEditForm({ ...editForm, encryptKey: event.target.value })}
              placeholder={
                editingChannel?.credentialsSet?.encryptKey
                  ? "已配置，留空保持不变"
                  : "未配置"
              }
            />
          </label>
          <label>
            审批人 open_id（逗号分隔）
            <input
              data-testid="channel-edit-approvers"
              value={editForm.approvers}
              onChange={(event) => setEditForm({ ...editForm, approvers: event.target.value })}
              placeholder="ou_xxx, ou_yyy；留空则仅任务创建人可审批"
            />
          </label>
        </form>
      </Dialog>

      <Dialog
        open={pendingChannelDelete !== null}
        onOpenChange={(open) => { if (!open) setPendingChannelDelete(null); }}
        title="删除飞书通道"
        description="删除后该通道不再接收消息；历史任务与消息记录保留。"
        footer={
          <>
            <Button variant="secondary" onClick={() => setPendingChannelDelete(null)}>取消</Button>
            <Button
              variant="danger"
              data-testid="channel-delete-confirm"
              loading={deleteChannel.isPending}
              onClick={() => {
                if (!pendingChannelDelete) return;
                deleteChannel.mutate(pendingChannelDelete.channelId, {
                  onSuccess: () => {
                    setNotice(`已删除通道「${pendingChannelDelete.displayName}」`);
                    setPendingChannelDelete(null);
                  },
                  onError: (err) => setError(messageOf(err)),
                });
              }}
            >
              删除
            </Button>
          </>
        }
      >
        <p>确定删除「{pendingChannelDelete?.displayName}」？</p>
      </Dialog>

      <Drawer
        open={shareTarget !== null}
        onOpenChange={(open) => { if (!open) setShareTarget(null); }}
        title={shareTarget?.kind === "source" ? "共享 Webhook 来源" : "共享定时任务"}
        description="仅创建者可设置访问范围；共享后其他成员只读查看，不能修改、启停或删除。"
        width={420}
      >
        {shareTarget ? (
          <GroupGrantPicker
            resourceType={shareTarget.kind}
            resourceKey={shareTarget.id}
            canEdit
            onNotice={setNotice}
            onError={setError}
          />
        ) : null}
      </Drawer>

      <Dialog
        open={pendingDelete !== null}
        onOpenChange={(open) => {
          if (!open) setPendingDelete(null);
        }}
        title="确认删除"
        description={
          pendingDelete
            ? `将删除「${pendingDelete.name}」及其配置，历史工单与审计保留。`
            : undefined
        }
        footer={
          <>
            <Button variant="ghost" onClick={() => setPendingDelete(null)}>
              取消
            </Button>
            <Button variant="danger" data-testid="confirm-delete" onClick={confirmDelete}>
              确认删除
            </Button>
          </>
        }
      >
        <p>此操作不可撤销。</p>
      </Dialog>
    </div>
  );
}
