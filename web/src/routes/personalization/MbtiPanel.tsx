/** 个性化 · MBTI：固定 16 型沟通风格画像选择（非心理测评，不展示伪百分比）。 */

import { useEffect, useState, type CSSProperties } from "react";
import {
  Button, ErrorState, Loading, Toast,
} from "@/components/ui";
import { usePersonality, useSetPersonality } from "@/features/personality/api";
import { useUpdateAgent } from "@/features/agents/api";
import type { AgentRow } from "@/lib/api/wire";
import { usePersonalizationCareT } from "@/lib/personalizationCareI18n";
import icons from "@/layouts/icons";
import styles from "./MbtiPanel.module.css";

interface MbtiType {
  code: string;
  name: string;
  nickname: string;
  description: string;
  emoji: string;
  color: string;
  traits: string[];
}

const GROUPS: Array<{
  key: string;
  label: string;
  icon: keyof typeof icons;
  types: MbtiType[];
}> = [
  {
    key: "analyst",
    label: "分析家 — 理性与策略",
    icon: "spark",
    types: [
      { code: "INTJ", name: "建筑师", nickname: "战略家", description: "富有想象力的战略家，对一切都有计划。", emoji: "🧙", color: "#7C3AED", traits: ["结论先行", "长期规划", "克制表达"] },
      { code: "INTP", name: "逻辑学家", nickname: "思想者", description: "富有创造力的发明家，对知识有着无尽渴望。", emoji: "🧠", color: "#8B5CF6", traits: ["拆解原理", "保留探索", "理性追问"] },
      { code: "ENTJ", name: "指挥官", nickname: "统帅", description: "大胆、富有想象力的领导者，总能找到方法。", emoji: "👑", color: "#DC2626", traits: ["目标导向", "推动决策", "倒排节奏"] },
      { code: "ENTP", name: "辩论家", nickname: "点子王", description: "聪明好奇的思想家，不会放过任何智力挑战。", emoji: "💡", color: "#EA580C", traits: ["正反论证", "点子密集", "快速试错"] },
    ],
  },
  {
    key: "diplomat",
    label: "外交家 — 共情与理想",
    icon: "users",
    types: [
      { code: "INFJ", name: "提倡者", nickname: "洞察者", description: "安静而有洞察力的理想主义者，追求深层意义。", emoji: "🔮", color: "#7C3AED", traits: ["洞察诉求", "温和坚定", "关注意义"] },
      { code: "INFP", name: "调停者", nickname: "理想家", description: "诗意、善良的利他主义者，总是热心助人。", emoji: "🌱", color: "#DB2777", traits: ["温柔倾听", "价值导向", "保留弹性"] },
      { code: "ENFJ", name: "主人公", nickname: "引路人", description: "富有魅力的鼓舞者，能让众人追随。", emoji: "🤝", color: "#059669", traits: ["鼓舞方向", "协调角色", "温暖外放"] },
      { code: "ENFP", name: "竞选者", nickname: "灵感源", description: "热情、有创造力的自由灵魂，总能找到微笑的理由。", emoji: "🎈", color: "#F59E0B", traits: ["发散灵感", "热情联结", "边做边调"] },
    ],
  },
  {
    key: "sentinel",
    label: "守护者 — 秩序与责任",
    icon: "shield",
    types: [
      { code: "ISTJ", name: "物流师", nickname: "执行者", description: "务实、重事实的可靠执行者。", emoji: "📋", color: "#2563EB", traits: ["事实优先", "清单执行", "稳重克制"] },
      { code: "ISFJ", name: "守卫者", nickname: "守护人", description: "非常敬业和温暖的守护者，时刻准备保护所爱之人。", emoji: "🛡️", color: "#6366F1", traits: ["照顾处境", "细节周到", "含蓄温暖"] },
      { code: "ESTJ", name: "总经理", nickname: "管理者", description: "出色的管理者，在管理事务和人员方面无与伦比。", emoji: "🏛️", color: "#DC2626", traits: ["明确责任", "进度优先", "直接务实"] },
      { code: "ESFJ", name: "执政官", nickname: "协调者", description: "极具同情心和责任感的社交达人，热心助人。", emoji: "💞", color: "#EC4899", traits: ["协调共识", "亲切热情", "提前分工"] },
    ],
  },
  {
    key: "explorer",
    label: "探险家 — 自由与行动",
    icon: "grid",
    types: [
      { code: "ISTP", name: "鉴赏家", nickname: "实干家", description: "大胆而实用的实验家，擅长使用各种工具。", emoji: "🔧", color: "#0891B2", traits: ["动手验证", "步骤简洁", "冷静排错"] },
      { code: "ISFP", name: "探险家", nickname: "体验者", description: "灵活有魅力的艺术家，随时准备探索和体验新事物。", emoji: "🎨", color: "#14B8A6", traits: ["直观建议", "柔和表达", "审美敏感"] },
      { code: "ESTP", name: "企业家", nickname: "行动派", description: "聪明、精力充沛、善于感知的人，喜欢活在边缘。", emoji: "🏄", color: "#EA580C", traits: ["最快可行", "现场应变", "干脆有活力"] },
      { code: "ESFP", name: "表演者", nickname: "气氛组", description: "自发、精力充沛、热情的表演者，身边从不无聊。", emoji: "🎤", color: "#F59E0B", traits: ["生动举例", "轻松互动", "随机应变"] },
    ],
  },
];

const ALL_TYPES = GROUPS.flatMap((group) => group.types);

export function MbtiPanel({ agent }: { agent?: AgentRow } = {}) {
  const ct = usePersonalizationCareT();
  const query = usePersonality();
  const saveUser = useSetPersonality();
  const updateAgent = useUpdateAgent();
  const [draft, setDraft] = useState<string | null>(null);
  const [notice, setNotice] = useState<{
    message: string;
    tone: "success" | "error";
  } | null>(null);

  useEffect(() => {
    if (agent) {
      setDraft(agent.mbti ?? null);
    } else if (query.data) {
      setDraft(query.data.mbti ?? null);
    }
  }, [agent, agent?.mbti, query.data]);

  if (!agent && query.isLoading) return <Loading label={ct("读取 MBTI 偏好…")} />;
  if (!agent && query.isError) {
    return (
      <ErrorState
        message={ct("MBTI 偏好加载失败")}
        onRetry={() => void query.refetch()}
      />
    );
  }

  const saved = agent ? (agent.mbti ?? null) : (query.data?.mbti ?? null);
  const pending = agent ? updateAgent.isPending : saveUser.isPending;
  const current = ALL_TYPES.find((item) => item.code === saved);

  async function apply(value: string | null) {
    setNotice(null);
    try {
      if (agent) {
        await updateAgent.mutateAsync({
          agentId: agent.agentId,
          body: { mbti: value ?? "" },
        });
      } else {
        await saveUser.mutateAsync(value);
      }
      setDraft(value);
      setNotice({
        message: value
          ? ct("已保存 {code}", { code: value })
          : ct("已清除风格偏好"),
        tone: "success",
      });
    } catch (cause) {
      setNotice({
        message: cause instanceof Error
          ? ct("保存失败：{message}", { message: cause.message })
          : ct("保存失败"),
        tone: "error",
      });
    }
  }

  return (
    <div className={styles.panel}>
      <div className={styles.top}>
        <div className={styles.summary}>
          <b>
            {current
              ? ct("当前：{code} · {name}", {
                code: current.code,
                name: ct(current.name),
              })
              : ct("当前有 16 种固定风格画像")}
          </b>
          <span data-testid="mbti-current">
            {current
              ? `${current.code} · ${ct(current.nickname)}`
              : ct("尚未选择风格偏好")}
          </span>
        </div>
        <div className={styles.actions}>
          {saved ? (
            <Button
              size="sm"
              variant="outline"
              data-testid="mbti-clear"
              loading={pending}
              onClick={() => void apply(null)}
            >
              {ct("清除")}
            </Button>
          ) : null}
          {draft !== saved ? (
            <Button
              size="sm"
              data-testid="mbti-save"
              loading={pending}
              onClick={() => void apply(draft)}
            >
              {ct("保存")}
            </Button>
          ) : null}
        </div>
      </div>

      <Toast
        message={notice?.message ?? null}
        tone={notice?.tone ?? "success"}
        onClose={() => setNotice(null)}
      />

      <p className={styles.lead} data-testid="mbti-fixed-style-note">
        {ct("以下为固定的 16 型沟通风格画像，不是心理测评，也不展示百分比分数； MBTI 只影响表达风格，不影响权限、工具、事实或任务执行。")}
        {" "}
        {ct(agent ? "当前保存到该专家。" : "当前保存到账号。")}
      </p>

      {GROUPS.map((group) => (
        <section key={group.key} className={styles.group}>
          <div className={styles.groupHead}>
            <svg viewBox="0 0 24 24" aria-hidden="true">
              <path d={icons[group.icon]} />
            </svg>
            <b>{ct(group.label)}</b>
          </div>
          <div className={styles.grid}>
            {group.types.map((type) => {
              const selected = draft === type.code;
              const isSaved = saved === type.code;
              return (
                <article
                  key={type.code}
                  role="button"
                  tabIndex={0}
                  aria-pressed={selected}
                  data-testid={`mbti-card-${type.code}`}
                  className={`${styles.card} ${selected ? styles.cardOn : ""}`}
                  style={{
                    borderTopColor: type.color,
                    "--type-color": type.color,
                  } as CSSProperties}
                  onClick={() => setDraft(type.code)}
                  onKeyDown={(event) => {
                    if (event.key === "Enter" || event.key === " ") {
                      event.preventDefault();
                      setDraft(type.code);
                    }
                  }}
                >
                  <div className={styles.cardHead}>
                    <span
                      className={styles.avatar}
                      style={{
                        background: `color-mix(in srgb, ${type.color} 16%, var(--surface))`,
                      }}
                    >
                      {type.emoji}
                    </span>
                    <span className={styles.identity}>
                      <b>
                        <span style={{ color: type.color }}>{type.code}</span>
                        {" "}{ct(type.name)}
                      </b>
                      <small>{ct(type.nickname)}</small>
                    </span>
                    {isSaved ? (
                      <span className={styles.savedMark} title={ct("已启用")}>✓</span>
                    ) : null}
                  </div>
                  <p className={styles.desc}>{ct(type.description)}</p>
                  <div className={styles.traits} data-testid={`mbti-traits-${type.code}`}>
                    {type.traits.map((trait) => (
                      <span key={trait} className={styles.trait}>{ct(trait)}</span>
                    ))}
                  </div>
                </article>
              );
            })}
          </div>
        </section>
      ))}
    </div>
  );
}
