/** 个性化 · MBTI：16 型人格偏好，只影响表达风格。 */

import { useEffect, useState } from "react";
import { Button, ErrorState, Loading, StatusTag } from "@/components/ui";
import { usePersonality, useSetPersonality } from "@/features/personality/api";
import { useUpdateAgent } from "@/features/agents/api";
import type { AgentRow } from "@/lib/api/wire";
import styles from "./PersonalizationPage.module.css";

interface MbtiType {
  code: string;
  name: string;
  description: string;
}

const GROUPS: Array<[string, string, MbtiType[]]> = [
  ["analyst", "分析家 · 理性与策略", [
    { code: "INTJ", name: "建筑师", description: "独立、长期主义，先搭结构再行动。" },
    { code: "INTP", name: "逻辑学家", description: "好奇、重推理，喜欢拆解问题本质。" },
    { code: "ENTJ", name: "指挥官", description: "目标导向，擅长组织资源和推进决策。" },
    { code: "ENTP", name: "辩论家", description: "思维活跃，喜欢挑战假设和探索新方案。" },
  ]],
  ["diplomat", "外交家 · 共情与理想", [
    { code: "INFJ", name: "提倡者", description: "洞察人心，关注意义与长期影响。" },
    { code: "INFP", name: "调停者", description: "温和、重视价值观，表达细腻。" },
    { code: "ENFJ", name: "主人公", description: "善于鼓舞他人，关注团队协作。" },
    { code: "ENFP", name: "竞选者", description: "热情、有创造力，喜欢连接想法与人。" },
  ]],
  ["sentinel", "守护者 · 秩序与责任", [
    { code: "ISTJ", name: "物流师", description: "务实可靠，重流程和事实。" },
    { code: "ISFJ", name: "守卫者", description: "细致、有耐心，重视照顾与稳定。" },
    { code: "ESTJ", name: "总经理", description: "直接、重执行，擅长建立秩序。" },
    { code: "ESFJ", name: "执政官", description: "热心、重关系，关注具体需求。" },
  ]],
  ["explorer", "探险家 · 自由与行动", [
    { code: "ISTP", name: "鉴赏家", description: "冷静、动手强，偏好简洁直接的方案。" },
    { code: "ISFP", name: "探险家", description: "敏感、重视体验，表达自然。" },
    { code: "ESTP", name: "企业家", description: "行动快、善应变，喜欢解决眼前问题。" },
    { code: "ESFP", name: "表演者", description: "外向、有感染力，关注当下体验。" },
  ]],
];

export function MbtiPanel({ agent }: { agent?: AgentRow } = {}) {
  const query = usePersonality();
  const saveUser = useSetPersonality();
  const updateAgent = useUpdateAgent();
  const [draft, setDraft] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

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
  const current = GROUPS.flatMap(([, , types]) => types)
    .find((item) => item.code === saved);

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

  return (
    <div className={styles.panel}>
      <div className={styles.panelNote}>
        {agent
          ? `当前专家「${agent.name}」的 MBTI 只影响该专家的表达风格。`
          : "MBTI 只影响表达风格，不影响权限、工具、事实或任务执行。"}
        {current ? (
          <span data-testid="mbti-current">
            {" "}当前：{current.code} · {current.name}
          </span>
        ) : (
          <span data-testid="mbti-current"> 当前未设置</span>
        )}
      </div>
      {notice ? <p className={styles.notice}>{notice}</p> : null}

      {GROUPS.map(([key, label, types]) => (
        <section key={key} className={styles.mbtiGroup}>
          <div className={styles.mbtiGroupHead}>
            <b>{label}</b>
          </div>
          <div className={styles.mbtiGrid}>
            {types.map((type) => (
              <button
                key={type.code}
                type="button"
                className={`${styles.mbtiCard} ${
                  draft === type.code ? styles.mbtiCardOn : ""
                }`}
                data-testid={`mbti-card-${type.code}`}
                onClick={() => setDraft(type.code)}
              >
                <span className={styles.mbtiCode}>{type.code}</span>
                <span className={styles.mbtiName}>{type.name}</span>
                <span className={styles.mbtiDesc}>{type.description}</span>
                {saved === type.code ? (
                  <StatusTag tone="green">已启用</StatusTag>
                ) : null}
              </button>
            ))}
          </div>
        </section>
      ))}

      <div className={styles.mbtiActions}>
        <span className={styles.sectionHint}>
          {draft ? `将保存为 ${draft}` : "未选择时保存会清除偏好"}
        </span>
        <span className={styles.spacer} />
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
        <Button
          size="sm"
          data-testid="mbti-save"
          loading={pending}
          disabled={draft === saved}
          onClick={() => void apply(draft)}
        >
          保存
        </Button>
      </div>
    </div>
  );
}
