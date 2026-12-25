/** 个性化 · 主动关怀：真实调度/触发设置 + 已发送记录。 */

import { useEffect, useState } from "react";
import { Link } from "react-router";
import {
  Button, Empty, ErrorState, Loading, StatusTag, Switch,
} from "@/components/ui";
import {
  useProactiveEvents, useProactiveSettings, useRunProactive,
  useSetProactiveSettings,
} from "@/features/proactive/api";
import type { ProactiveEvent, ProactiveSettings } from "@/lib/api/wire";
import { usePersonalizationCareT } from "@/lib/personalizationCareI18n";
import styles from "./ProactiveCareTab.module.css";

type Draft = Omit<ProactiveSettings, "lastRunAt">;

const DEFAULT_DRAFT: Draft = {
  enabled: false,
  scheduleEnabled: true,
  dailyTime: "09:00",
  idleHours: 0,
  emotionTrigger: true,
  conversationTrigger: true,
  cooldownHours: 4,
  modelEnabled: true,
};

const TRIGGER_LABELS: Record<ProactiveEvent["trigger"], string> = {
  schedule: "定时问候",
  idle: "空闲提醒",
  emotion: "情绪关怀",
  conversation: "对话关怀",
  manual: "手动触发",
};

const SOURCE_LABELS: Record<ProactiveEvent["generationSource"], string> = {
  template: "模板",
  model: "模型生成",
  model_filtered: "模型过滤回退",
};

function formatTime(value: string | null | undefined) {
  if (!value) return "—";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return date.toLocaleString("zh-CN", {
    month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit",
  });
}

export function ProactiveCareTab({
  agentId, onNotice, onError,
}: {
  agentId?: string;
  onNotice: (message: string) => void;
  onError: (message: string) => void;
}) {
  const ct = usePersonalizationCareT();
  const settingsQuery = useProactiveSettings(agentId);
  const eventsQuery = useProactiveEvents(agentId);
  const save = useSetProactiveSettings(agentId);
  const run = useRunProactive(agentId);
  const [draft, setDraft] = useState<Draft>(DEFAULT_DRAFT);

  useEffect(() => {
    const data = settingsQuery.data;
    if (!data) return;
    setDraft({
      enabled: data.enabled,
      scheduleEnabled: data.scheduleEnabled,
      dailyTime: data.dailyTime,
      idleHours: data.idleHours,
      emotionTrigger: data.emotionTrigger,
      conversationTrigger: data.conversationTrigger,
      cooldownHours: data.cooldownHours,
      modelEnabled: data.modelEnabled ?? true,
    });
  }, [settingsQuery.data]);

  if (!agentId) {
    return <Empty title={ct("先选择一个专家")} hint={ct("主动关怀按专家配置。")} />;
  }
  if (settingsQuery.isLoading) return <Loading label={ct("读取主动关怀设置…")} />;
  if (settingsQuery.isError) {
    return (
      <ErrorState
        message={ct("主动关怀设置加载失败")}
        onRetry={() => void settingsQuery.refetch()}
      />
    );
  }

  function patch(next: Partial<Draft>) {
    setDraft((current) => ({ ...current, ...next }));
  }

  function saveSettings() {
    save.mutate(draft, {
      onSuccess: () => onNotice(draft.enabled
        ? ct("已保存主动关怀设置") : ct("已关闭主动关怀")),
      onError: (cause) => onError(
        cause instanceof Error ? cause.message : ct("保存失败"),
      ),
    });
  }

  function runNow() {
    run.mutate(undefined, {
      onSuccess: (event) => {
        if (event.status === "sent") onNotice(ct("已发送一条主动关怀"));
        else {
          onError(ct("发送失败：{reason}", {
            reason: event.reason ?? ct("未知原因"),
          }));
        }
      },
      onError: (cause) => onError(
        cause instanceof Error ? cause.message : ct("发送失败"),
      ),
    });
  }

  const events = eventsQuery.data?.items ?? [];
  const activeTriggers = [
    draft.scheduleEnabled ? "定时" : "",
    draft.idleHours > 0 ? "空闲" : "",
    draft.emotionTrigger ? "情绪" : "",
    draft.conversationTrigger ? "对话" : "",
  ].filter(Boolean);

  return (
    <div className={styles.panel}>
      <section className={styles.card}>
        <div className={styles.head}>
          <div>
            <h3>{ct("主动关怀")}</h3>
            <p>
              {ct("按定时、空闲、情绪和对话信号，在当前专家的会话里主动发一条消息。 只有已开启并命中的触发才会真正发送。")}
            </p>
          </div>
          <Switch
            testId="proactive-enabled"
            label={ct("开启主动关怀")}
            checked={draft.enabled}
            onChange={(enabled) => patch({ enabled })}
          />
        </div>

        <div className={styles.statusLine}>
          <StatusTag tone={draft.enabled ? "green" : "neutral"}>
            {draft.enabled ? ct("已开启") : ct("已关闭")}
          </StatusTag>
          <span>
            {activeTriggers.length
              ? ct("已选：{list}", {
                list: activeTriggers.map((trigger) => ct(trigger)).join(" / "),
              })
              : ct("尚未选择触发方式")}
          </span>
          {settingsQuery.data?.lastRunAt ? (
            <span>
              {ct("上次发送：{time}", {
                time: formatTime(settingsQuery.data.lastRunAt),
              })}
            </span>
          ) : null}
        </div>

        <div className={styles.grid}>
          <div className={styles.option}>
            <span>
              <b>{ct("每日问候")}</b>
              <small>{ct("在指定时间附近发送一次，超过 3 小时窗口不再补发。")}</small>
            </span>
            <span className={styles.optionControls}>
              <input
                type="time"
                aria-label={ct("每日问候时间")}
                data-testid="proactive-daily-time"
                value={draft.dailyTime}
                disabled={!draft.scheduleEnabled}
                onChange={(event) => patch({ dailyTime: event.target.value })}
              />
              <Switch
                testId="proactive-schedule"
                label={ct("开启每日问候")}
                checked={draft.scheduleEnabled}
                onChange={(scheduleEnabled) => patch({ scheduleEnabled })}
              />
            </span>
          </div>

          <div className={styles.option}>
            <span>
              <b>{ct("空闲提醒")}</b>
              <small>{ct("连续 N 小时没有新消息时提醒一次；0 表示关闭。")}</small>
            </span>
            <span className={styles.optionControls}>
              <input
                type="number"
                aria-label={ct("空闲小时数")}
                min={0}
                max={168}
                data-testid="proactive-idle-hours"
                value={draft.idleHours}
                onChange={(event) => patch({
                  idleHours: Number(event.target.value) || 0,
                })}
              />
              <span className={styles.unit}>{ct("小时")}</span>
            </span>
          </div>

          <div className={styles.option}>
            <span>
              <b>{ct("情绪关怀")}</b>
              <small>{ct("最近 48 小时的情绪日记为焦虑/低落/疲惫时触发一次。")}</small>
            </span>
            <Switch
              testId="proactive-emotion"
              label={ct("开启情绪关怀")}
              checked={draft.emotionTrigger}
              onChange={(emotionTrigger) => patch({ emotionTrigger })}
            />
          </div>

          <div className={styles.option}>
            <span>
              <b>{ct("对话关怀")}</b>
              <small>{ct("最近 24 小时的消息出现压力信号时触发一次。")}</small>
            </span>
            <Switch
              testId="proactive-conversation"
              label={ct("开启对话关怀")}
              checked={draft.conversationTrigger}
              onChange={(conversationTrigger) => patch({
                conversationTrigger,
              })}
            />
          </div>

          <div className={styles.option}>
            <span>
              <b>{ct("发送间隔")}</b>
              <small>{ct("两次主动消息之间至少间隔这么久，避免打扰。")}</small>
            </span>
            <span className={styles.optionControls}>
              <input
                type="number"
                aria-label={ct("发送间隔小时数")}
                min={1}
                max={168}
                data-testid="proactive-cooldown"
                value={draft.cooldownHours}
                onChange={(event) => patch({
                  cooldownHours: Number(event.target.value) || 1,
                })}
              />
              <span className={styles.unit}>{ct("小时")}</span>
            </span>
          </div>

          <div className={styles.option}>
            <span>
              <b>{ct("模型生成文案")}</b>
              <small>
                {ct("已配置模型时尝试生成；未配置、失败或输出未通过安全过滤时回退模板。")}
              </small>
            </span>
            <Switch
              testId="proactive-model"
              label={ct("开启模型生成文案")}
              checked={draft.modelEnabled}
              onChange={(modelEnabled) => patch({ modelEnabled })}
            />
          </div>
        </div>

        <div className={styles.actions}>
          <Button
            variant="outline"
            data-testid="proactive-run"
            loading={run.isPending}
            onClick={runNow}
          >
            {ct("立即关怀一次")}
          </Button>
          <Button
            data-testid="proactive-save"
            loading={save.isPending}
            onClick={saveSettings}
          >
            {ct("保存设置")}
          </Button>
        </div>
      </section>

      <section className={styles.card}>
        <div className={styles.head}>
          <div>
            <h3>{ct("发送记录")}</h3>
            <p>{ct("每次真正写入会话的消息都会留在这里，失败也会记录。")}</p>
          </div>
          <span className={styles.count}>{ct("{n} 条", { n: events.length })}</span>
        </div>
        {eventsQuery.isLoading ? (
          <Loading label={ct("载入发送记录…")} />
        ) : eventsQuery.isError ? (
          <ErrorState
            message={ct("发送记录加载失败")}
            onRetry={() => void eventsQuery.refetch()}
          />
        ) : events.length === 0 ? (
          <Empty
            title={ct("还没有发送过主动关怀")}
            hint={ct("开启设置后，命中触发条件时会自动出现在这里。")}
          />
        ) : (
          <div className={styles.events}>
            {events.map((event) => (
              <article
                key={event.eventId}
                className={styles.event}
                data-testid="proactive-event"
              >
                <div className={styles.eventHead}>
                  <b>{ct(TRIGGER_LABELS[event.trigger] ?? event.trigger)}</b>
                  <StatusTag tone={event.status === "sent" ? "green" : "red"}>
                    {event.status === "sent" ? ct("已发送") : ct("发送失败")}
                  </StatusTag>
                  <span data-testid="proactive-event-source">
                    <StatusTag
                      tone={event.generationSource === "model" ? "blue" : "neutral"}
                    >
                      {ct(SOURCE_LABELS[event.generationSource] ?? event.generationSource)}
                    </StatusTag>
                  </span>
                  <span className={styles.spacer} />
                  <time>{formatTime(event.createdAt)}</time>
                </div>
                <p>{event.message}</p>
                <div className={styles.eventFoot}>
                  <span>
                    {event.generationModel
                      ? ct("模型：{model} · ", { model: event.generationModel })
                      : ""}
                    {event.reason || "—"}
                  </span>
                  <span className={styles.spacer} />
                  {event.threadId ? (
                    <Link to={`/chat?threadId=${event.threadId}`}>{ct("打开会话")}</Link>
                  ) : null}
                </div>
              </article>
            ))}
          </div>
        )}
      </section>
    </div>
  );
}
