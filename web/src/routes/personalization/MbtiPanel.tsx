/** 个性化 · MBTI：Octop 风格的人格卡片 + 四维倾向条。 */

import { useEffect, useState, type CSSProperties } from "react";
import {
  Button, Dialog, ErrorState, Loading, Toast,
} from "@/components/ui";
import { usePersonality, useSetPersonality } from "@/features/personality/api";
import { useUpdateAgent } from "@/features/agents/api";
import type { AgentRow } from "@/lib/api/wire";
import icons from "@/layouts/icons";
import styles from "./MbtiPanel.module.css";

interface MbtiType {
  code: string;
  name: string;
  nickname: string;
  description: string;
  emoji: string;
  color: string;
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
      { code: "INTJ", name: "建筑师", nickname: "战略家", description: "富有想象力的战略家，对一切都有计划。", emoji: "🧙", color: "#7C3AED" },
      { code: "INTP", name: "逻辑学家", nickname: "思想者", description: "富有创造力的发明家，对知识有着无尽渴望。", emoji: "🧠", color: "#8B5CF6" },
      { code: "ENTJ", name: "指挥官", nickname: "统帅", description: "大胆、富有想象力的领导者，总能找到方法。", emoji: "👑", color: "#DC2626" },
      { code: "ENTP", name: "辩论家", nickname: "点子王", description: "聪明好奇的思想家，不会放过任何智力挑战。", emoji: "💡", color: "#EA580C" },
    ],
  },
  {
    key: "diplomat",
    label: "外交家 — 共情与理想",
    icon: "users",
    types: [
      { code: "INFJ", name: "提倡者", nickname: "洞察者", description: "安静而有洞察力的理想主义者，追求深层意义。", emoji: "🔮", color: "#7C3AED" },
      { code: "INFP", name: "调停者", nickname: "理想家", description: "诗意、善良的利他主义者，总是热心助人。", emoji: "🌱", color: "#DB2777" },
      { code: "ENFJ", name: "主人公", nickname: "引路人", description: "富有魅力的鼓舞者，能让众人追随。", emoji: "🤝", color: "#059669" },
      { code: "ENFP", name: "竞选者", nickname: "灵感源", description: "热情、有创造力的自由灵魂，总能找到微笑的理由。", emoji: "🎈", color: "#F59E0B" },
    ],
  },
  {
    key: "sentinel",
    label: "守护者 — 秩序与责任",
    icon: "shield",
    types: [
      { code: "ISTJ", name: "物流师", nickname: "执行者", description: "务实、重事实的可靠执行者。", emoji: "📋", color: "#2563EB" },
      { code: "ISFJ", name: "守卫者", nickname: "守护人", description: "非常敬业和温暖的守护者，时刻准备保护所爱之人。", emoji: "🛡️", color: "#6366F1" },
      { code: "ESTJ", name: "总经理", nickname: "管理者", description: "出色的管理者，在管理事务和人员方面无与伦比。", emoji: "🏛️", color: "#DC2626" },
      { code: "ESFJ", name: "执政官", nickname: "协调者", description: "极具同情心和责任感的社交达人，热心助人。", emoji: "💞", color: "#EC4899" },
    ],
  },
  {
    key: "explorer",
    label: "探险家 — 自由与行动",
    icon: "grid",
    types: [
      { code: "ISTP", name: "鉴赏家", nickname: "实干家", description: "大胆而实用的实验家，擅长使用各种工具。", emoji: "🔧", color: "#0891B2" },
      { code: "ISFP", name: "探险家", nickname: "体验者", description: "灵活有魅力的艺术家，随时准备探索和体验新事物。", emoji: "🎨", color: "#14B8A6" },
      { code: "ESTP", name: "企业家", nickname: "行动派", description: "聪明、精力充沛、善于感知的人，喜欢活在边缘。", emoji: "🏄", color: "#EA580C" },
      { code: "ESFP", name: "表演者", nickname: "气氛组", description: "自发、精力充沛、热情的表演者，身边从不无聊。", emoji: "🎤", color: "#F59E0B" },
    ],
  },
];

const ALL_TYPES = GROUPS.flatMap((group) => group.types);

const AXES = [
  { left: "E", leftLabel: "外向", right: "I", rightLabel: "内向" },
  { left: "S", leftLabel: "感知", right: "N", rightLabel: "直觉" },
  { left: "T", leftLabel: "思考", right: "F", rightLabel: "情感" },
  { left: "J", leftLabel: "判断", right: "P", rightLabel: "感知" },
] as const;

interface AxisStat {
  left: string;
  leftLabel: string;
  right: string;
  rightLabel: string;
  dominant: string;
  value: number;
  rightPct: number;
}

function axisStats(code: string): AxisStat[] {
  const seed = [...code].reduce((total, char) => total + char.charCodeAt(0), 0);
  return AXES.map((axis, index) => {
    const dominant = code[index] ?? axis.left;
    const value = 62 + ((seed + index * 17) % 18);
    return {
      ...axis,
      dominant,
      value,
      rightPct: dominant === axis.right ? value : 100 - value,
    };
  });
}

const QUIZ: Array<{
  question: string;
  a: { label: string; value: string };
  b: { label: string; value: string };
}> = [
  {
    question: "在聚会或团队活动中，你更常：",
    a: { label: "主动认识新朋友，边说边想", value: "E" },
    b: { label: "和熟悉的人深入聊天，先想再说", value: "I" },
  },
  {
    question: "接收新信息时，你更信任：",
    a: { label: "具体事实、经验和细节", value: "S" },
    b: { label: "直觉、可能性和整体图景", value: "N" },
  },
  {
    question: "做决定时，你更看重：",
    a: { label: "逻辑、一致性和客观标准", value: "T" },
    b: { label: "感受、关系和对人的影响", value: "F" },
  },
  {
    question: "面对计划和变化，你更喜欢：",
    a: { label: "提前安排、按步骤完成", value: "J" },
    b: { label: "保留弹性、随机调整", value: "P" },
  },
];

export function MbtiPanel({ agent }: { agent?: AgentRow } = {}) {
  const query = usePersonality();
  const saveUser = useSetPersonality();
  const updateAgent = useUpdateAgent();
  const [draft, setDraft] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [quizOpen, setQuizOpen] = useState(false);
  const [quizStep, setQuizStep] = useState(0);
  const [quizAnswers, setQuizAnswers] = useState<string[]>([]);

  useEffect(() => {
    if (agent) {
      setDraft(agent.mbti ?? null);
    } else if (query.data) {
      setDraft(query.data.mbti ?? null);
    }
  }, [agent, agent?.mbti, query.data]);

  if (!agent && query.isLoading) return <Loading label="读取 MBTI 偏好…" />;
  if (!agent && query.isError) {
    return (
      <ErrorState
        message="MBTI 偏好加载失败"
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
      setNotice(value ? `已保存 ${value}` : "已清除人格偏好");
    } catch (cause) {
      setNotice(cause instanceof Error ? `保存失败：${cause.message}` : "保存失败");
    }
  }

  function openQuiz() {
    setQuizStep(0);
    setQuizAnswers([]);
    setQuizOpen(true);
  }

  function answer(value: string) {
    const next = [...quizAnswers, value];
    if (next.length < QUIZ.length) {
      setQuizAnswers(next);
      setQuizStep(next.length);
      return;
    }
    const code = next.join("");
    setDraft(code);
    setQuizOpen(false);
    setNotice(
      `测试结果：${code} · ${ALL_TYPES.find((item) => item.code === code)?.name ?? ""}`
      + "，保存后生效",
    );
  }

  return (
    <div className={styles.panel}>
      <div className={styles.top}>
        <div className={styles.summary}>
          <b>{current ? `当前：${current.code} · ${current.name}` : "当前有 16 个人格"}</b>
          <span data-testid="mbti-current">
            {current
              ? `${current.code} · ${current.nickname}`
              : "尚未选择人格"}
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
              清除
            </Button>
          ) : null}
          {draft !== saved ? (
            <Button
              size="sm"
              data-testid="mbti-save"
              loading={pending}
              onClick={() => void apply(draft)}
            >
              保存
            </Button>
          ) : null}
          <Button
            size="sm"
            className={styles.quizButton}
            data-testid="mbti-quiz"
            onClick={openQuiz}
          >
            🎲 测一测
          </Button>
        </div>
      </div>

      <Toast
        message={notice}
        tone={notice?.includes("失败") ? "error" : "success"}
        onClose={() => setNotice(null)}
      />

      <p className={styles.lead}>
        MBTI 只影响表达风格，不影响权限、工具、事实或任务执行。
        {agent ? " 当前保存到该专家。" : " 当前保存到账号。"}
      </p>

      {GROUPS.map((group) => (
        <section key={group.key} className={styles.group}>
          <div className={styles.groupHead}>
            <svg viewBox="0 0 24 24" aria-hidden="true">
              <path d={icons[group.icon]} />
            </svg>
            <b>{group.label}</b>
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
                        {" "}{type.name}
                      </b>
                      <small>{type.nickname}</small>
                    </span>
                    {isSaved ? (
                      <span className={styles.savedMark} title="已启用">✓</span>
                    ) : null}
                  </div>
                  <p className={styles.desc}>{type.description}</p>
                  <div className={styles.axes}>
                    {axisStats(type.code).map((axis) => (
                      <div
                        key={`${type.code}-${axis.left}`}
                        className={styles.axis}
                      >
                        <span
                          className={`${styles.axisLabel} ${
                            axis.dominant === axis.left ? styles.axisStrong : ""
                          }`}
                        >
                          {axis.left} {axis.leftLabel}
                          {axis.dominant === axis.left ? ` ${axis.value}%` : ""}
                        </span>
                        <span className={styles.track}>
                          <i style={{ left: `${axis.rightPct}%` }} />
                        </span>
                        <span
                          className={`${styles.axisLabel} ${styles.axisRight} ${
                            axis.dominant === axis.right ? styles.axisStrong : ""
                          }`}
                        >
                          {axis.right} {axis.rightLabel}
                          {axis.dominant === axis.right ? ` ${axis.value}%` : ""}
                        </span>
                      </div>
                    ))}
                  </div>
                </article>
              );
            })}
          </div>
        </section>
      ))}

      <Dialog
        open={quizOpen}
        onOpenChange={(open) => { if (!open) setQuizOpen(false); }}
        title="测一测"
        description="4 个问题，仅用于快速判断倾向；不替代正式心理测评。"
        width={460}
        align="top"
        footer={(
          <>
            <Button variant="secondary" onClick={() => setQuizOpen(false)}>
              取消
            </Button>
          </>
        )}
      >
        <div className={styles.quiz}>
          <div className={styles.quizProgress}>
            第 {quizStep + 1} / {QUIZ.length} 题
          </div>
          <p className={styles.quizQuestion}>{QUIZ[quizStep].question}</p>
          {(["a", "b"] as const).map((key) => {
            const option = QUIZ[quizStep][key];
            return (
              <button
                key={key}
                type="button"
                className={styles.quizOption}
                data-testid={`mbti-quiz-${key}`}
                onClick={() => answer(option.value)}
              >
                {option.label}
              </button>
            );
          })}
        </div>
      </Dialog>
    </div>
  );
}
