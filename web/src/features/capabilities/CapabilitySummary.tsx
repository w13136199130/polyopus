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
      return effective.model || "默认";
    case "memory":
      return effective.memory.enabled ? "开" : "关";
    case "skills":
      return `${effective.skills.length} 项`;
    case "tools":
      return `${effective.tools.length} 项`;
    case "subagents":
      return `${effective.subagents.length} 项`;
    case "knowledge":
      return `${effective.knowledge.length} 项`;
    case "connectors":
      return `${effective.connectors.length} 项`;
    case "channels":
      return `${effective.channels.length} 项`;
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
  const query = useAgentExplain(agentId, capability, undefined, threadId);
  if (query.isLoading) return <div className={styles.loading}>解释中…</div>;
  if (query.isError || !query.data) {
    return <div className={styles.loading}>无法解释该能力</div>;
  }
  const data = query.data;
  return (
    <div className={styles.detail}>
      <dl className={styles.kv}>
        <div><dt>状态</dt><dd>{data.enabled ? "可用" : "不可用"}</dd></div>
        <div><dt>来源</dt><dd>{SOURCE_LABEL[data.source]}</dd></div>
        <div><dt>原因</dt><dd>{REASON_LABEL[data.reason] ?? data.reason}</dd></div>
        <div><dt>版本</dt><dd>{data.versionId ? `v${data.versionId}` : "草稿"}</dd></div>
      </dl>
      {data.value.length > 0 ? (
        <>
          <div className={styles.subhead}>生效项</div>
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
  const [openKey, setOpenKey] = useState<CapabilityKey | null>(null);
  const query = useAgentEffective(agent?.agentId ?? null, threadId);

  if (!agent) return null;
  if (query.isLoading) return <div className={styles.loading}>载入能力…</div>;
  if (query.isError || !query.data) {
    return <div className={styles.loading}>能力信息不可用</div>;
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
          title="查看本会话的有效能力"
          onClick={() => setOpenKey("tools")}
        >
          能力 · {overrides > 0 ? `${overrides} 覆盖` : "继承"}
        </Button>
        <Dialog
          open={openKey !== null}
          onOpenChange={(open) => { if (!open) setOpenKey(null); }}
          title="本会话能力"
          description={overrides > 0
            ? `${overrides} 项来自本会话覆盖，其余继承自专家。`
            : "全部继承自专家。"}
          width={560}
        >
          <div className={styles.rows}>
            {ROWS.map(([key, label]) => {
              const source = sourceOf(effective, key);
              return (
                <div key={key} className={styles.row} data-testid={`chat-capability-${key}`}>
                  <span className={styles.rowLabel}>{label}</span>
                  <span className={styles.rowValue}>{summaryOf(effective, key)}</span>
                  <span className={`${styles.source} ${sourceClass(source)}`}>
                    {SOURCE_LABEL[source]}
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
        <span className={styles.caption}>当前能力</span>
        <span className={styles.version}>
          {agent.status === "published" ? `v${agent.version}` : "草稿"}
        </span>
        {overrides > 0 ? (
          <span className={styles.override}>{overrides} 项会话覆盖</span>
        ) : null}
      </div>
      <div className={styles.chips}>
        {ROWS.map(([key, label]) => {
          const source = sourceOf(effective, key);
          return (
            <button
              key={key}
              type="button"
              className={`${styles.chip} ${sourceClass(source)}`}
              data-testid={`capability-${key}`}
              aria-label={`${label}：${summaryOf(effective, key)}，来源：${SOURCE_LABEL[source]}`}
              title={`${label}：${SOURCE_LABEL[source]}`}
              onClick={() => setOpenKey(key)}
            >
              <span>{label}</span>
              <b>{summaryOf(effective, key)}</b>
              {source !== "expert" ? <em>{SOURCE_LABEL[source]}</em> : null}
            </button>
          );
        })}
      </div>
      <Dialog
        open={openKey !== null}
        onOpenChange={(open) => { if (!open) setOpenKey(null); }}
        title={`${labelOf(openKey)} · 能力来源`}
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
