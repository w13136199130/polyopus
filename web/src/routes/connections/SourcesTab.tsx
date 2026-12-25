/**
 * Connections → Sources (V05-20). v0.5 only exposes webhook and schedule
 * sources; the secret is rendered once, immediately after creation, and is
 * never read back from the API.
 */

import { useState } from "react";
import { Button, Dialog, Drawer, Empty, ErrorState, Loading, useToastFeedback } from "@/components/ui";
import { getLocale } from "@/lib/i18n";
import { connectivityText, useConnectivityT } from "@/lib/connectivityI18n";
import { useCan } from "@/lib/auth/permissions";
import { useSession } from "@/lib/auth/session";
import { GroupGrantPicker } from "@/features/grants/GroupGrantPicker";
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
import type { SourceView } from "@/lib/api/wire";
import styles from "./SourcesTab.module.css";

function messageOf(error: unknown): string {
  return error instanceof Error ? error.message : connectivityText("操作失败");
}

function fmtTime(ts: number | null): string {
  if (!ts) return "—";
  const locale = getLocale() === "en-US" ? "en-US" : "zh-CN";
  return new Date(ts * 1000).toLocaleString(locale);
}

type PendingDelete =
  | { kind: "source"; id: string; name: string }
  | { kind: "cron"; id: string; name: string }
  | null;

export function SourcesTab() {
  const ct = useConnectivityT();
  const { user } = useSession();
  const userId = user?.userId ?? "";
  const canSourceWrite = useCan("source:write");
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
  const [jobText, setJobText] = useState(() => ct("/polyopus 定时任务"));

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
      setNotice(ct("已创建来源「{name}」", { name: created.name }));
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
      setNotice(ct("已创建定时任务「{name}」，下次 {time}", {
        name: job.name,
        time: fmtTime(job.nextRunAt),
      }));
      setJobName("");
    } catch (err) {
      setError(messageOf(err));
    }
  }

  async function fireTest(source: SourceView) {
    resetError();
    try {
      const ticketId = await sendTestWebhook(source);
      setNotice(ticketId
        ? ct("已触发任务 {id}", { id: ticketId })
        : ct("已发送 webhook"));
    } catch (err) {
      setError(messageOf(err));
    }
  }

  async function probeCallback(source: SourceView) {
    resetError();
    try {
      const result = await testReply.mutateAsync(source.sourceId);
      if (result.delivered) {
        setNotice(ct("回调成功（HTTP {status}）", { status: result.statusCode ?? 200 }));
      } else {
        setError(ct("回调失败：{error}", {
          error: result.error ?? `HTTP ${result.statusCode ?? "?"}`,
        }));
      }
    } catch (err) {
      setError(messageOf(err));
    }
  }

  function confirmDelete() {
    if (!pendingDelete) return;
    const action = pendingDelete;
    setPendingDelete(null);
    if (action.kind === "source") {
      deleteSource.mutate(action.id, {
        onSuccess: () => setNotice(ct("已删除来源「{name}」", { name: action.name })),
        onError: (err) => setError(messageOf(err)),
      });
    } else {
      deleteJob.mutate(action.id, {
        onSuccess: () => setNotice(ct("已删除定时任务「{name}」", { name: action.name })),
        onError: (err) => setError(messageOf(err)),
      });
    }
  }

  return (
    <div className={styles.page}>
        {secretNotice ? (
          <div className={styles.secret} data-testid="source-secret-once">
            <strong>{ct("密钥只显示一次")}</strong>
            <span>{secretNotice.name}</span>
            <code>{secretNotice.secret}</code>
            <Button size="sm" variant="secondary" onClick={() => setSecretNotice(null)}>
              {ct("我已保存")}
            </Button>
          </div>
        ) : null}
        <section className={styles.panel}>
          <div className={styles.panelHead}>
            <h2>{ct("Webhook 来源")}</h2>
            <span className={styles.hint}>
              {ct("外部系统向此地址推送事件；Gate 通过后自动建单，密钥只在创建时显示一次。")}
            </span>
          </div>
          <form className={styles.form} onSubmit={(event) => void submitWebhook(event)}>
            <label>
              {ct("名称")}
              <input
                data-testid="source-name-input"
                required
                value={name}
                onChange={(event) => setName(event.target.value)}
                placeholder={ct("CI 通知")}
              />
            </label>
            <label>
              {ct("允许 actor")}
              <input
                data-testid="source-actor-input"
                value={actor}
                onChange={(event) => setActor(event.target.value)}
                placeholder="alice"
              />
            </label>
            <label>
              {ct("显式触发模式")}
              <input
                data-testid="source-pattern-input"
                value={pattern}
                onChange={(event) => setPattern(event.target.value)}
                placeholder="/polyopus"
              />
            </label>
            <label>
              {ct("回调 URL（可选）")}
              <input
                data-testid="source-callback-input"
                value={callbackUrl}
                onChange={(event) => setCallbackUrl(event.target.value)}
                placeholder="https://example.com/hook"
              />
            </label>
            <label>
              {ct("回复风格")}
              <select
                value={replyStyle}
                onChange={(event) => setReplyStyle(event.target.value as "structured" | "full")}
              >
                <option value="structured">{ct("structured（webhook JSON）")}</option>
                <option value="full">{ct("full（Web Markdown）")}</option>
              </select>
            </label>
            <label className={styles.check}>
              <input
                data-testid="source-secret-checkbox"
                type="checkbox"
                checked={generateSecret}
                onChange={(event) => setGenerateSecret(event.target.checked)}
              />
              {ct("生成签名 secret")}
            </label>
            <Button
              type="submit"
              data-testid="source-create-submit"
              loading={createSource.isPending}
              disabled={!canSourceWrite}
            >
              {ct("创建来源")}
            </Button>
          </form>

          {sourcesQuery.isLoading ? (
            <Loading label={ct("载入来源…")} />
          ) : sourcesQuery.isError ? (
            <ErrorState message={ct("来源加载失败")} onRetry={() => void sourcesQuery.refetch()} />
          ) : webhookSources.length === 0 ? (
            <Empty title={ct("还没有 webhook 来源")} hint={ct("填上面的表单创建第一个来源。")} />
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
                          {ct("共享只读")}
                        </span>
                      ) : null}
                    </div>
                    <div className={styles.meta}>
                      <code>{source.sourceId}</code>
                      {source.callbackUrl ? (
                        <span>{ct("回调 {url}", { url: source.callbackUrl })}</span>
                      ) : null}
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
                      {ct("发测试事件")}
                    </Button>
                    {source.callbackUrl ? (
                      <Button
                        size="sm"
                        variant="secondary"
                        loading={testReply.isPending}
                        disabled={!canSourceWrite || !owner}
                        onClick={() => void probeCallback(source)}
                      >
                        {ct("测试回调")}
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
                          source.status === "active" ? ct("来源已暂停") : ct("来源已恢复"),
                        ),
                        onError: (err) => setError(messageOf(err)),
                      })}
                    >
                      {source.status === "active" ? ct("暂停") : ct("恢复")}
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
                        {ct("共享")}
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
                      {ct("删除")}
                    </Button>
                  </div>
                </li>
              ))}
            </ul>
          )}
        </section>

        <section className={styles.panel}>
          <div className={styles.panelHead}>
            <h2>{ct("定时任务")}</h2>
            <span className={styles.hint}>
              {ct("cron/interval/once 走同一个 intake 管线；时区显式。")}
            </span>
          </div>
          <form className={styles.form} onSubmit={(event) => void submitSchedule(event)}>
            <label>
              {ct("名称")}
              <input
                data-testid="schedule-name-input"
                required
                value={jobName}
                onChange={(event) => setJobName(event.target.value)}
                placeholder={ct("每日巡检")}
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
              {ct("时区")}
              <input
                data-testid="schedule-timezone-input"
                required
                value={jobTimezone}
                onChange={(event) => setJobTimezone(event.target.value)}
              />
            </label>
            <label>
              {ct("触发文本")}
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
              {ct("创建定时任务")}
            </Button>
          </form>

          {jobsQuery.isLoading ? (
            <Loading label={ct("载入定时任务…")} />
          ) : jobsQuery.isError ? (
            <ErrorState
              message={ct("定时任务加载失败")}
              onRetry={() => void jobsQuery.refetch()}
            />
          ) : jobs.length === 0 ? (
            <Empty
              title={ct("还没有定时任务")}
              hint={ct("用 cron/interval/once 创建第一个。")}
            />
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
                          {ct("共享只读")}
                        </span>
                      ) : null}
                    </div>
                    <div className={styles.meta}>
                      <code>{job.schedule}</code>
                      <span>{job.timezone}</span>
                      <span>{ct("下次 {time}", { time: fmtTime(job.nextRunAt) })}</span>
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
                          job.enabled ? ct("定时任务已暂停") : ct("定时任务已启用"),
                        ),
                        onError: (err) => setError(messageOf(err)),
                      })}
                    >
                      {job.enabled ? ct("暂停") : ct("启用")}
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
                        {ct("共享")}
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
                      {ct("删除")}
                    </Button>
                  </div>
                </li>
              ))}
            </ul>
          )}
        </section>

      <Drawer
        open={shareTarget !== null}
        onOpenChange={(open) => { if (!open) setShareTarget(null); }}
        title={shareTarget?.kind === "source"
          ? ct("共享 Webhook 来源")
          : ct("共享定时任务")}
        description={ct("仅创建者可设置访问范围；共享后其他成员只读查看，不能修改、启停或删除。")}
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
        title={ct("确认删除")}
        description={
          pendingDelete
            ? ct("将删除「{name}」及其配置，历史工单与审计保留。", {
              name: pendingDelete.name,
            })
            : undefined
        }
        footer={
          <>
            <Button variant="ghost" onClick={() => setPendingDelete(null)}>
              {ct("取消")}
            </Button>
            <Button variant="danger" data-testid="confirm-delete" onClick={confirmDelete}>
              {ct("确认删除")}
            </Button>
          </>
        }
      >
        <p>{ct("此操作不可撤销。")}</p>
      </Dialog>
    </div>
  );
}
