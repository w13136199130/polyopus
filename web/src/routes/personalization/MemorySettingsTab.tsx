/** 记忆设置：Octop 式分区列表，沿用 PolyOpus 主题色。 */

import { useEffect, useState } from "react";
import { Button, ErrorState, Loading, Switch } from "@/components/ui";
import type { MemorySettings } from "@/lib/api/wire";
import { getLocale } from "@/lib/i18n";
import { usePersonalizationMemoryT } from "@/lib/personalizationMemoryI18n";
import {
  useExtractionJobs,
  useMemoryExport,
  useMemoryPause,
  useMemorySettings,
  useMemorySummary,
  useRetryExtractionJob,
  useSetMemoryPause,
  useSetMemorySettings,
} from "@/features/memory/api";
import { useModels } from "@/features/chat/api";
import icons from "@/layouts/icons";
import styles from "./MemoryPanel.module.css";

const DEFAULTS: MemorySettings = {
  enabled: true,
  captureMode: "turn_end",
  idleMinutes: 5,
  intervalMinutes: 360,
  extractorModel: "",
  lastRunAt: null,
};

export function MemorySettingsTab({
  agentId, onNotice, onError,
}: {
  agentId?: string;
  onNotice: (message: string) => void;
  onError: (message: string) => void;
}) {
  const ct = usePersonalizationMemoryT();
  const settingsQuery = useMemorySettings(agentId);
  const saveSettings = useSetMemorySettings(agentId);
  const pauseQuery = useMemoryPause();
  const setPause = useSetMemoryPause();
  const exportMemory = useMemoryExport();
  const modelsQuery = useModels();
  const summaryQuery = useMemorySummary(agentId);
  const extractionJobsQuery = useExtractionJobs();
  const retryExtraction = useRetryExtractionJob();
  const [draft, setDraft] = useState<MemorySettings>(DEFAULTS);

  useEffect(() => {
    if (settingsQuery.data) setDraft(settingsQuery.data);
  }, [settingsQuery.data]);

  if (settingsQuery.isLoading) return <Loading label={ct("读取记忆设置…")} />;
  if (settingsQuery.isError) {
    return (
      <ErrorState
        message={ct("记忆设置加载失败")}
        onRetry={() => void settingsQuery.refetch()}
      />
    );
  }

  const paused = pauseQuery.data?.paused ?? false;
  const extractorModels = (modelsQuery.data?.items ?? []).filter(
    (model) => model.configured,
  );
  const retrieval = summaryQuery.data?.retrieval;
  const extractionStats = extractionJobsQuery.data?.stats;
  const failedJobs = (extractionJobsQuery.data?.items ?? []).filter(
    (job) => job.status === "failed",
  );

  function save() {
    saveSettings.mutate(
      {
        enabled: draft.enabled,
        captureMode: draft.captureMode,
        idleMinutes: draft.idleMinutes,
        intervalMinutes: draft.intervalMinutes,
        extractorModel: draft.extractorModel,
      },
      {
        onSuccess: () => onNotice(ct("已保存记忆提取设置")),
        onError: (err) => onError(
          err instanceof Error ? err.message : ct("保存失败"),
        ),
      },
    );
  }

  return (
    <div className={styles.settings}>
      <header className={styles.settingsHeader}>
        <span className={styles.settingsHeaderIcon}>
          <svg viewBox="0 0 24 24" aria-hidden="true">
            <path d={icons.database} />
          </svg>
        </span>
        <div>
          <h2>{ct("记忆设置")}</h2>
          <p>{ct("控制当前专家是否使用记忆，以及对话内容何时被整理成长记忆。")}</p>
        </div>
      </header>

      <div className={styles.infoBanner} data-testid="memory-retrieval-note">
        <b>
          {ct("召回方式：{label}", {
            label: retrieval?.label ? ct(retrieval.label) : ct("关键词召回"),
          })}
        </b>
        <span>
          {retrieval
            ? ct("{description}；{scoring}", {
              description: retrieval.description,
              scoring: retrieval.scoring,
            })
            : ct("字符/二元组重合 + 类型提示 + 置信度加权；配置语义 embedding 后自动升级为混合召回。")}
        </span>
        {retrieval?.embedding?.model ? (
          <span data-testid="memory-retrieval-embedding">
            {ct("语义 embedding：{provider} / {model} ({strategy})", {
              provider: retrieval.embedding.provider
                ?? retrieval.embedding.serviceId ?? "",
              model: retrieval.embedding.model,
              strategy: retrieval.embedding.strategy ?? "remote",
            })}
          </span>
        ) : null}
        {retrieval?.fallbackReason ? (
          <span data-testid="memory-retrieval-fallback">
            {ct("当前降级原因：{reason}", {
              reason: retrieval.fallbackReason,
            })}
          </span>
        ) : null}
      </div>

      <section className={styles.settingsList}>
        <div className={styles.settingsRow}>
          <span className={styles.rowIcon}>
            <svg viewBox="0 0 24 24" aria-hidden="true">
              <path d={icons.database} />
            </svg>
          </span>
          <div className={styles.rowBody}>
            <h3>{ct("存储记忆")}</h3>
            <p>{ct("允许专家读取已有记忆，并从新对话中持续积累记忆。")}</p>
          </div>
          <div className={styles.rowControl}>
            <span className={draft.enabled ? styles.stateOn : styles.stateOff}>
              {draft.enabled ? ct("已开启") : ct("已关闭")}
            </span>
            <Switch
              checked={draft.enabled}
              label={ct("启用记忆")}
              testId="memory-extract-enabled"
              onChange={(next) => setDraft((current) => ({
                ...current, enabled: next,
              }))}
            />
          </div>
        </div>

        <div className={styles.rowDivider} />

        <div className={styles.settingsRow}>
          <span className={styles.rowIcon}>
            <svg viewBox="0 0 24 24" aria-hidden="true">
              <path d={icons.spark} />
            </svg>
          </span>
          <div className={styles.rowBody}>
            <h3>{ct("记忆提取时机")}</h3>
            <p>{ct("选择何时把对话记忆整理为可召回的长期记忆。")}</p>
            <div className={styles.radioGroup}>
              {[
                ["turn_end", "回合结束立即提炼", "每次回复完成后立即整理，最及时。"],
                ["idle", "对话空闲后提炼", "等对话安静一段时间再提炼，记忆质量最好。"],
                ["interval", "固定间隔提炼", "每隔固定时间批量提炼，可能整理到进行中的对话。"],
              ].map(([value, title, hint]) => (
                <label
                  key={value}
                  className={`${styles.radioOption} ${
                    draft.captureMode === value ? styles.radioOn : ""
                  }`}
                >
                  <input
                    type="radio"
                    name="memory-capture-mode"
                    value={value}
                    data-testid={`memory-capture-${value}`}
                    checked={draft.captureMode === value}
                    onChange={() => setDraft((current) => ({
                      ...current,
                      captureMode: value as MemorySettings["captureMode"],
                    }))}
                  />
                  <span className={styles.radioText}>
                    <b>
                      {ct(title)}
                      {value === "idle" ? (
                        <em className={styles.recommendTag}>{ct("推荐")}</em>
                      ) : null}
                    </b>
                    <small>{ct(hint)}</small>
                    {value === "idle" && draft.captureMode === "idle" ? (
                      <span className={styles.inlineNumber}>
                        {ct("对话空闲")}
                        <input
                          type="number"
                          min={0}
                          max={1440}
                          data-testid="memory-idle-minutes"
                          value={draft.idleMinutes}
                          onChange={(event) => setDraft((current) => ({
                            ...current,
                            idleMinutes: Number(event.target.value) || 0,
                          }))}
                        />
                        {ct("分钟后提炼")}
                      </span>
                    ) : null}
                    {value === "interval" && draft.captureMode === "interval" ? (
                      <span className={styles.inlineNumber}>
                        {ct("每")}
                        <input
                          type="number"
                          min={1}
                          max={10080}
                          data-testid="memory-interval-minutes"
                          value={draft.intervalMinutes}
                          onChange={(event) => setDraft((current) => ({
                            ...current,
                            intervalMinutes: Number(event.target.value) || 1,
                          }))}
                        />
                        {ct("分钟提炼一次")}
                      </span>
                    ) : null}
                  </span>
                </label>
              ))}
            </div>
            <div className={styles.infoBanner}>
              {ct("空闲时间只决定何时开始提炼；请求超时或临时服务错误会按设置重试， 模型不可用时自动回退规则提取，不会阻塞对话；失败原因会记录到审计日志（memory.extract_fallback）。")}
            </div>
          </div>
        </div>

        <div className={styles.rowDivider} />

        <div className={styles.settingsRow}>
          <span className={styles.rowIcon}>
            <svg viewBox="0 0 24 24" aria-hidden="true">
              <path d={icons.cpu} />
            </svg>
          </span>
          <div className={styles.rowBody}>
            <h3>{ct("记忆提取模型")}</h3>
            <p>{ct("选择规则提取或一个已配置模型；模型失败会自动回退规则。")}</p>
            <select
              className={styles.settingsSelect}
              data-testid="memory-extractor-model"
              value={draft.extractorModel}
              onChange={(event) => setDraft((current) => ({
                ...current, extractorModel: event.target.value,
              }))}
            >
              <option value="">{ct("规则提取（不使用模型）")}</option>
              {extractorModels.map((model) => (
                <option key={model.modelId} value={model.name}>
                  {model.name}
                </option>
              ))}
            </select>
          </div>
        </div>

        <div className={styles.rowDivider} />

        <div className={styles.settingsRow}>
          <span className={styles.rowIcon}>
            <svg viewBox="0 0 24 24" aria-hidden="true">
              <path d={icons.inbox} />
            </svg>
          </span>
          <div className={styles.rowBody} data-testid="memory-extraction-jobs">
            <h3>{ct("提取失败队列")}</h3>
            <p>
              {ct("模型抽取失败时保留原始素材与错误原因，可修正模型配置后幂等重试； 同一批素材重复失败只更新同一条任务。")}
            </p>
            <span className={styles.cardHint} data-testid="memory-extraction-stats">
              {ct("失败 {failed} · 运行中 {running} · 已完成 {done}", {
                failed: extractionStats?.failed ?? 0,
                running: extractionStats?.running ?? 0,
                done: extractionStats?.done ?? 0,
              })}
            </span>
            {extractionJobsQuery.isLoading ? (
              <Loading label={ct("读取提取失败队列…")} />
            ) : extractionJobsQuery.isError ? (
              <ErrorState
                message={ct("提取失败队列加载失败")}
                onRetry={() => void extractionJobsQuery.refetch()}
              />
            ) : failedJobs.length === 0 ? (
              <span className={styles.cardHint} data-testid="memory-extraction-empty">
                {ct("暂无失败任务")}
              </span>
            ) : (
              <div className={styles.extractionList}>
                {failedJobs.map((job) => (
                  <div
                    key={job.jobId}
                    className={styles.extractionJob}
                    data-testid="memory-extraction-job"
                  >
                    <div className={styles.extractionBody}>
                      <b>{job.error || job.errorCode || ct("未知错误")}</b>
                      <span>
                        {ct("模型 {model} · 线程 {thread} · 原始事件 {events} · 已尝试 {attempts} 次", {
                          model: job.model || ct("规则提取"),
                          thread: job.threadId || "—",
                          events: job.rawEventIds.length,
                          attempts: job.attempts,
                        })}
                      </span>
                      {job.errorCode ? (
                        <small>
                          {ct("错误码：{code}", { code: job.errorCode })}
                        </small>
                      ) : null}
                    </div>
                    <Button
                      size="sm"
                      variant="outline"
                      data-testid="memory-extraction-retry"
                      loading={retryExtraction.isPending}
                      onClick={() => retryExtraction.mutate(job.jobId, {
                        onSuccess: (result) => onNotice(
                          result.status === "done"
                            ? ct("已重试记忆提取")
                            : ct("重试后仍未提取成功"),
                        ),
                        onError: (err) => onError(
                          err instanceof Error ? err.message : ct("重试失败"),
                        ),
                      })}
                    >
                      {ct("重试")}
                    </Button>
                  </div>
                ))}
              </div>
            )}
          </div>
        </div>

        <div className={styles.rowDivider} />

        <div className={styles.settingsRow}>
          <span className={styles.rowIcon}>
            <svg viewBox="0 0 24 24" aria-hidden="true">
              <path d={icons.sliders} />
            </svg>
          </span>
          <div className={styles.rowBody}>
            <h3>{ct("记忆高级设置")}</h3>
            <p>{ct("账号级暂停、导出与作用范围。")}</p>
            <div className={styles.advanced}>
              <div className={styles.settingRow}>
                <span className={styles.pauseLabel}>{ct("暂停写入（账号级）")}</span>
                <Switch
                  checked={paused}
                  disabled={pauseQuery.isLoading || setPause.isPending}
                  label={ct("暂停记忆写入")}
                  testId="memory-pause"
                  onChange={(next) =>
                    setPause.mutate({ paused: next }, {
                      onSuccess: () => onNotice(
                        next ? ct("已暂停记忆写入") : ct("已恢复记忆写入"),
                      ),
                      onError: (err) => onError(
                        err instanceof Error ? err.message : ct("状态更新失败"),
                      ),
                    })}
                />
                <span className={styles.cardHint}>
                  {paused ? ct("当前已暂停写入。") : ct("当前会按规则写入记忆。")}
                </span>
              </div>
              <div className={styles.settingRow}>
                <Button
                  size="sm"
                  variant="outline"
                  loading={exportMemory.isPending}
                  onClick={() => exportMemory.mutate("json", {
                    onSuccess: (data) => {
                      const blob = new Blob(
                        [JSON.stringify(data, null, 2)],
                        { type: "application/json;charset=utf-8" },
                      );
                      const url = URL.createObjectURL(blob);
                      const anchor = document.createElement("a");
                      anchor.href = url;
                      anchor.download = "polyopus-memories.json";
                      anchor.click();
                      URL.revokeObjectURL(url);
                    },
                    onError: (err) => onError(
                      err instanceof Error ? err.message : ct("导出失败"),
                    ),
                  })}
                >
                  {ct("导出 JSON")}
                </Button>
              </div>
              <p className={styles.scopeNote}>
                {`${agentId
                  ? ct("当前查看的是所选专家的记忆；专家记忆包含该专家自己的条目和账号级（*）条目。")
                  : ct("当前查看的是账号级记忆，未按专家过滤。")}${
                  ct("暂停写入仍是账号级设置；MEMORY.md / USER.md 为只读投影。")
                }`}
              </p>
              <span className={styles.cardHint}>
                {ct("最近一次后台提取：{time}", {
                  time: settingsQuery.data?.lastRunAt
                    ? new Date(settingsQuery.data.lastRunAt).toLocaleString(
                      getLocale() === "en-US" ? "en-US" : "zh-CN",
                    )
                    : ct("尚未运行"),
                })}
              </span>
            </div>
          </div>
        </div>
      </section>

      <footer className={styles.settingsFooter}>
        <span className={styles.cardHint}>
          {ct("保存后新会话生效；当前对话不会被删除。")}
        </span>
        <Button
          data-testid="memory-settings-save"
          loading={saveSettings.isPending}
          onClick={save}
        >
          {ct("保存")}
        </Button>
      </footer>
    </div>
  );
}
