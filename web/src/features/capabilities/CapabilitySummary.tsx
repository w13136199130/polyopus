/** CAP-05: effective capability badges + explain dialog. */

import { useState } from "react";
import { Button, Dialog } from "@/components/ui";
import { useAgentEffective, useAgentExplain } from "@/features/agents/api";
import type {
  AgentEffective,
  AgentRow,
  CapabilityKey,
  CapabilitySource,
} from "@/lib/api/wire";
import {
  personalizationShellText, usePersonalizationShellT,
} from "@/lib/personalizationShellI18n";
import styles from "./CapabilitySummary.module.css";

const ROWS: ReadonlyArray<readonly [CapabilityKey, string]> = [
  ["model", "模型"],
  ["skills", "技能"],
  ["tools", "工具"],
  ["subagents", "子智能体"],
  ["knowledge", "知识库"],
  ["connectors", "连接器"],
  ["channels", "通道"],
  ["memory", "记忆"],
];

const SOURCE_LABEL: Record<CapabilitySource, string> = {
  catalog: "目录",
  expert: "专家",
  session: "本会话",
};

const REASON_LABEL: Record<string, string> = {
  default_open: "默认开放",
  expert_allowlist: "专家显式启用",
  expert_disabled: "专家显式关闭",
  global_disabled: "实例级禁用",
  not_registered: "未注册",
  session_override: "本会话覆盖",
  selected: "本会话选择",
  not_selected: "未选择",
  bound: "已绑定",
  not_bound: "未绑定",
  missing: "不存在",
  tenant_disabled: "实例级下架",
  empty: "未配置",
  configured: "已配置",
  model_mismatch: "模型不一致",
  not_item_addressable: "不支持逐项解释",
};

function sourceOf(effective: AgentEffective, key: CapabilityKey): CapabilitySource {
  return effective.provenance[key] ?? "expert";
}

function sourceClass(source: CapabilitySource): string {
  if (source === "session") return styles.session;
  if (source === "catalog") return styles.catalog;
  return styles.expert;
}

function summaryOf(effective: AgentEffective, key: CapabilityKey): string {
  switch (key) {
    case "model":
      return effective.model || personalizationShellText("默认");
    case "memory":
      return personalizationShellText(effective.memory.enabled ? "开" : "关");
    case "skills":
      return personalizationShellText("{n} 项", { n: effective.skills.length });
    case "tools":
      return personalizationShellText("{n} 项", { n: effective.tools.length });
    case "subagents":
      return personalizationShellText("{n} 项", {
        n: effective.subagents.length,
      });
    case "knowledge":
      return personalizationShellText("{n} 项", {
        n: effective.knowledge.length,
      });
    case "connectors":
      return personalizationShellText("{n} 项", {
        n: effective.connectors.length,
      });
    case "channels":
      return personalizationShellText("{n} 项", {
        n: effective.channels.length,
      });
    default:
      return "—";
  }
}

function labelOf(key: CapabilityKey | null): string {
  return ROWS.find(([rowKey]) => rowKey === key)?.[1] ?? "能力";
}

function Explanation({
  agentId, capability, threadId,
}: {
  agentId: string;
  capability: CapabilityKey;
  threadId?: string | null;
}) {
  const ct = usePersonalizationShellT();
  const query = useAgentExplain(agentId, capability, undefined, threadId);
  if (query.isLoading) return <div className={styles.loading}>{ct("解释中…")}</div>;
  if (query.isError || !query.data) {
    return <div className={styles.loading}>{ct("无法解释该能力")}</div>;
  }
  const data = query.data;
  return (
    <div className={styles.detail}>
      <dl className={styles.kv}>
        <div><dt>{ct("状态")}</dt><dd>{ct(data.enabled ? "可用" : "不可用")}</dd></div>
        <div><dt>{ct("来源")}</dt><dd>{ct(SOURCE_LABEL[data.source])}</dd></div>
        <div><dt>{ct("原因")}</dt><dd>{ct(REASON_LABEL[data.reason] ?? data.reason)}</dd></div>
        <div><dt>{ct("版本")}</dt><dd>{data.versionId ? `v${data.versionId}` : ct("草稿")}</dd></div>
      </dl>
      {data.value.length > 0 ? (
        <>
          <div className={styles.subhead}>{ct("生效项")}</div>
          <ul className={styles.values} data-testid="capability-values">
            {data.value.slice(0, 20).map((value) => (
              <li key={value}>{value}</li>
            ))}
          </ul>
        </>
      ) : null}
    </div>
  );
}

export interface CapabilitySummaryProps {
  agent: AgentRow | null | undefined;
  threadId?: string | null;
  /** Chat header: one compact button + a full list dialog. */
  compact?: boolean;
}

export function CapabilitySummary({
  agent, threadId, compact = false,
}: CapabilitySummaryProps) {
  const ct = usePersonalizationShellT();
  const [openKey, setOpenKey] = useState<CapabilityKey | null>(null);
  const query = useAgentEffective(agent?.agentId ?? null, threadId);

  if (!agent) return null;
  if (query.isLoading) return <div className={styles.loading}>{ct("载入能力…")}</div>;
  if (query.isError || !query.data) {
    return <div className={styles.loading}>{ct("能力信息不可用")}</div>;
  }

  const effective = query.data;
  const overrides = ROWS.filter(
    ([key]) => sourceOf(effective, key) === "session",
  ).length;

  if (compact) {
    return (
      <>
        <Button
          size="sm"
          variant="ghost"
          data-testid="chat-capability-button"
          title={ct("查看本会话的有效能力")}
          onClick={() => setOpenKey("tools")}
        >
          {ct("能力 · {status}", {
            status: overrides > 0
              ? ct("{n} 覆盖", { n: overrides })
              : ct("继承"),
          })}
        </Button>
        <Dialog
          open={openKey !== null}
          onOpenChange={(open) => { if (!open) setOpenKey(null); }}
          title={ct("本会话能力")}
          description={overrides > 0
            ? ct("{n} 项来自本会话覆盖，其余继承自专家。", { n: overrides })
            : ct("全部继承自专家。")}
          width={560}
        >
          <div className={styles.rows}>
            {ROWS.map(([key, label]) => {
              const source = sourceOf(effective, key);
              return (
                <div key={key} className={styles.row} data-testid={`chat-capability-${key}`}>
                  <span className={styles.rowLabel}>{ct(label)}</span>
                  <span className={styles.rowValue}>{summaryOf(effective, key)}</span>
                  <span className={`${styles.source} ${sourceClass(source)}`}>
                    {ct(SOURCE_LABEL[source])}
                  </span>
                </div>
              );
            })}
          </div>
        </Dialog>
      </>
    );
  }

  return (
    <div className={styles.wrap} data-testid="capability-summary">
      <div className={styles.meta}>
        <span className={styles.caption}>{ct("当前能力")}</span>
        <span className={styles.version}>
          {agent.status === "published" ? `v${agent.version}` : ct("草稿")}
        </span>
        {overrides > 0 ? (
          <span className={styles.override}>
            {ct("{n} 项会话覆盖", { n: overrides })}
          </span>
        ) : null}
      </div>
      <div className={styles.chips}>
        {ROWS.map(([key, label]) => {
          const source = sourceOf(effective, key);
          const value = summaryOf(effective, key);
          const sourceText = ct(SOURCE_LABEL[source]);
          return (
            <button
              key={key}
              type="button"
              className={`${styles.chip} ${sourceClass(source)}`}
              data-testid={`capability-${key}`}
              aria-label={ct("{label}：{value}，来源：{source}", {
                label: ct(label),
                value,
                source: sourceText,
              })}
              title={ct("{label}：{source}", { label: ct(label), source: sourceText })}
              onClick={() => setOpenKey(key)}
            >
              <span>{ct(label)}</span>
              <b>{value}</b>
              {source !== "expert" ? <em>{sourceText}</em> : null}
            </button>
          );
        })}
      </div>
      <Dialog
        open={openKey !== null}
        onOpenChange={(open) => { if (!open) setOpenKey(null); }}
        title={ct("{label} · 能力来源", { label: ct(labelOf(openKey)) })}
        width={560}
      >
        {openKey ? (
          <Explanation
            agentId={agent.agentId}
            capability={openKey}
            threadId={threadId}
          />
        ) : null}
      </Dialog>
    </div>
  );
}
