import { useEffect, useState } from "react";
import { Button, Drawer } from "@/components/ui";
import type {
  MemoryAtom, MemoryHit, MemoryKind, MemoryStatus,
} from "@/lib/api/wire";
import { getLocale, type Locale } from "@/lib/i18n";
import {
  personalizationMemoryText, usePersonalizationMemoryT,
} from "@/lib/personalizationMemoryI18n";
import { memoryKindLabel } from "@/features/memory/api";
import icons from "@/layouts/icons";
import pageStyles from "./PersonalizationPage.module.css";
import styles from "./MemoryPanel.module.css";

export type Tab =
  | "overview" | "tree" | "profile" | "strong" | "userfile" | "emotion"
  | "care" | "sediment" | "events" | "threads" | "longterm" | "settings";

export const TABS: Array<[Tab, string, keyof typeof icons]> = [
  ["overview", "概览", "spark"],
  ["tree", "记忆树", "folder"],
  ["profile", "用户画像", "users"],
  ["strong", "强记忆", "shield"],
  ["userfile", "用户档案", "book"],
  ["emotion", "情绪日记", "chat"],
  ["care", "主动关怀", "send"],
  ["sediment", "记忆沉淀", "inbox"],
  ["events", "整理记录", "clock"],
  ["threads", "对话记录", "folder"],
  ["longterm", "长期记忆", "database"],
  ["settings", "设置", "sliders"],
];

export const KINDS: MemoryKind[] = ["preference", "fact", "profile", "episode", "skill"];
export const KIND_COLORS: Record<MemoryKind, string> = {
  fact: "#1677FF",
  preference: "#722ED1",
  episode: "#FA8C16",
  profile: "#13C2C2",
  skill: "#52C41A",
};
export const STATUSES: Array<["all" | MemoryStatus, string]> = [
  ["all", "全部"],
  ["active", "生效中"],
  ["retired", "已退休"],
];

export const SEDIMENT_STATUSES: Array<
  ["all" | "active" | "pending_review" | "retired", string]
> = [
  ["all", "全部"],
  ["pending_review", "待沉淀"],
  ["active", "已采纳"],
  ["retired", "已忽略"],
];

export const EMOTION_MOODS: Array<[string, string, string]> = [
  ["happy", "开心", "😊"],
  ["calm", "平静", "😌"],
  ["tired", "疲惫", "😴"],
  ["anxious", "焦虑", "😰"],
  ["excited", "兴奋", "🤩"],
  ["sad", "低落", "😔"],
];

export const EVENT_LABELS: Record<string, string> = {
  promoted: "采纳",
  deleted: "忽略/删除",
  merged: "合并",
  superseded: "被替代",
  raw: "原始素材",
  candidate: "候选",
};

export function statusTone(status: string): "green" | "amber" | "neutral" {
  if (status === "active") return "green";
  if (status === "pending_review") return "amber";
  return "neutral";
}

export function formatTime(
  value?: string | null,
  locale: Locale = getLocale(),
): string {
  if (!value) return "—";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "—";
  return date.toLocaleString(locale === "en-US" ? "en-US" : "zh-CN", {
    month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit",
  });
}

export function memorySourceLabel(
  source?: string | null,
  locale: Locale = getLocale(),
): string {
  if (source === "explicit_user") {
    return personalizationMemoryText("用户显式写入", undefined, locale);
  }
  if (source === "explicit_user_request") {
    return personalizationMemoryText("用户显式要求", undefined, locale);
  }
  if (source === "assistant_inferred") {
    return personalizationMemoryText("助手推断", undefined, locale);
  }
  if (source === "import") return personalizationMemoryText("导入", undefined, locale);
  if (source === "migration") return personalizationMemoryText("迁移", undefined, locale);
  return source || personalizationMemoryText("未知来源", undefined, locale);
}

export function evidenceSummary(
  evidence?: Record<string, unknown> | null,
  locale: Locale = getLocale(),
): string {
  if (!evidence) return personalizationMemoryText("无额外证据", undefined, locale);
  const parts: string[] = [];
  const thread = evidence.thread_id ?? evidence.threadId;
  const turn = evidence.turn_id ?? evidence.turnId;
  if (typeof thread === "string" && thread) {
    parts.push(personalizationMemoryText("会话 {thread}", { thread }, locale));
  }
  if (typeof turn === "string" && turn) {
    parts.push(personalizationMemoryText("回合 {turn}", { turn }, locale));
  }
  if (typeof evidence.by === "string" && evidence.by) {
    parts.push(personalizationMemoryText("记录人 {by}", { by: evidence.by }, locale));
  }
  if (typeof evidence.model === "string" && evidence.model) {
    parts.push(personalizationMemoryText("模型 {model}", { model: evidence.model }, locale));
  }
  if (typeof evidence.rule === "string" && evidence.rule) {
    parts.push(personalizationMemoryText("规则 {rule}", { rule: evidence.rule }, locale));
  }
  return parts.length
    ? parts.join(" · ")
    : personalizationMemoryText("无额外证据", undefined, locale);
}

function percent(value?: number): string {
  return `${Math.round((value ?? 0) * 100)}%`;
}

export function MemoryWhyBox({ hit }: { hit: MemoryHit }) {
  const ct = usePersonalizationMemoryT();
  const source = hit.source ?? hit.atom.source;
  const evidence = hit.evidence ?? hit.atom.evidence;
  const explanation = hit.explanation;
  const vector = explanation?.components.vector;
  const vectorText = vector?.available
    ? `${percent(vector.score)} × ${percent(vector.weight)}`
    : `${ct("不可用")}${
      vector?.error ? ct("（{error}）", { error: vector.error }) : ""
    } × ${percent(vector?.weight)}`;
  return (
    <div className={styles.whyBox} data-testid="memory-why">
      <div className={styles.whyTitle}>
        <b>{ct("为什么记这条")}</b>
        <span data-testid="memory-why-source">
          {ct("来源：{source}", { source: memorySourceLabel(source) })}
        </span>
      </div>
      <p data-testid="memory-why-evidence">
        {ct("证据：{evidence}", { evidence: evidenceSummary(evidence) })}
      </p>
      {explanation ? (
        <>
          <div className={styles.explainGrid}>
            <span className={styles.explainChip} data-testid="explain-lexical">
              {ct("词面 {score} × {weight}", {
                score: percent(explanation.components.lexical.score),
                weight: percent(explanation.weights.lexical),
              })}
            </span>
            <span className={styles.explainChip} data-testid="explain-vector">
              {ct("向量 {text}", { text: vectorText })}
            </span>
            <span className={styles.explainChip} data-testid="explain-recency">
              {ct("新鲜度 {score} × {weight}", {
                score: percent(explanation.components.recency.score),
                weight: percent(explanation.weights.recency),
              })}
            </span>
            <span className={styles.explainChip} data-testid="explain-confidence">
              {ct("置信度 {score} × {weight}", {
                score: percent(explanation.components.confidence.score),
                weight: percent(explanation.weights.confidence),
              })}
            </span>
          </div>
          <span className={styles.whyTotal} data-testid="memory-why-total">
            {explanation.mode === "hybrid" ? ct("混合召回") : ct("关键词召回")}
            {" · "}{ct("综合得分 {score}", { score: hit.score.toFixed(4) })}
          </span>
        </>
      ) : null}
    </div>
  );
}

export function dayLabel(value: string): string {
  return value.slice(5).replace("-", "/");
}

export function emptyGrowth(): Array<{ date: string; count: number }> {
  const days: Array<{ date: string; count: number }> = [];
  const now = new Date();
  for (let offset = 6; offset >= 0; offset -= 1) {
    const day = new Date(now);
    day.setDate(now.getDate() - offset);
    days.push({ date: day.toISOString().slice(0, 10), count: 0 });
  }
  return days;
}

export interface MemoryValues {
  kind: MemoryKind;
  text: string;
  status: MemoryStatus;
}

export function MemoryDrawer({
  open, atom, pending, onClose, onSubmit,
}: {
  open: boolean;
  atom: MemoryAtom | null;
  pending: boolean;
  onClose: () => void;
  onSubmit: (values: MemoryValues) => void;
}) {
  const ct = usePersonalizationMemoryT();
  const [kind, setKind] = useState<MemoryKind>(atom?.kind ?? "preference");
  const [text, setText] = useState(atom?.text ?? "");
  const [status, setStatus] = useState<MemoryStatus>(atom?.status ?? "active");
  useEffect(() => {
    setKind(atom?.kind ?? "preference");
    setText(atom?.text ?? "");
    setStatus(atom?.status ?? "active");
  }, [atom]);

  return (
    <Drawer
      open={open}
      onOpenChange={(next) => { if (!next) onClose(); }}
      title={atom ? ct("纠错记忆") : ct("新增记忆")}
      description={atom ? atom.id : ct("显式写入一条记忆，立即生效")}
      footer={
        <>
          <Button variant="ghost" onClick={onClose}>{ct("取消")}</Button>
          <Button
            data-testid="memory-save"
            loading={pending}
            disabled={!text.trim()}
            onClick={() => onSubmit({ kind, text, status })}
          >
            {ct("保存")}
          </Button>
        </>
      }
    >
      <div className={pageStyles.form}>
        <label className={pageStyles.field}>
          {ct("类型")}
          <select value={kind} onChange={(event) => setKind(event.target.value as MemoryKind)}>
            {KINDS.map((value) => (
              <option key={value} value={value}>{memoryKindLabel(value)}</option>
            ))}
          </select>
        </label>
        <label className={pageStyles.field}>
          {ct("内容 *")}
          <textarea
            data-testid="memory-text"
            rows={5}
            value={text}
            onChange={(event) => setText(event.target.value)}
          />
        </label>
        {atom ? (
          <label className={pageStyles.field}>
            {ct("状态")}
            <select value={status} onChange={(event) => setStatus(event.target.value as MemoryStatus)}>
              <option value="active">{ct("生效中")}</option>
              <option value="pending_review">{ct("待复核")}</option>
              <option value="retired">{ct("已退休")}</option>
            </select>
          </label>
        ) : null}
      </div>
    </Drawer>
  );
}
