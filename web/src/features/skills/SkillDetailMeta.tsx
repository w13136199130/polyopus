/** Shared skill metadata/usage block for progressive-disclosure detail drawers. */

import type { Skill } from "@/lib/api/wire";
import { getLocale } from "@/lib/i18n";
import { useSkillsT } from "@/lib/skillsI18n";
import { useSkillUsage } from "./api";
import { skillUsageReasonLabel } from "./display";
import styles from "./SkillDetailMeta.module.css";

function formatTime(ts?: number | null): string {
  if (!ts) return "—";
  return new Date(ts * 1000).toLocaleString(
    getLocale() === "en-US" ? "en-US" : "zh-CN",
    { month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit" },
  );
}

export function SkillDetailMeta({
  skill, showUsage = true,
}: {
  skill: Skill;
  showUsage?: boolean;
}) {
  const ct = useSkillsT();
  const usage = useSkillUsage(skill.skillId, showUsage);
  const dependencies = skill.dependencies ?? [];
  const allowedTools = skill.allowedTools ?? [];
  const status = skill.dependencyStatus;
  const missing = status?.missingDependencies ?? [];

  return (
    <section className={styles.wrap} data-testid="skill-detail-meta">
      <div className={styles.grid}>
        <div className={styles.field}>
          <span>{ct("版本")}</span>
          <b data-testid="skill-detail-version">{skill.version || "1.0.0"}</b>
        </div>
        <div className={styles.field}>
          <span>{ct("允许工具")}</span>
          <b data-testid="skill-detail-allowed-tools">
            {allowedTools.length ? allowedTools.join("、") : ct("继承策略交集")}
          </b>
        </div>
        <div className={styles.fieldWide}>
          <span>{ct("什么时候用")}</span>
          <p data-testid="skill-detail-when-to-use">
            {skill.whenToUse || ct("未声明")}
          </p>
        </div>
        <div className={styles.fieldWide}>
          <span>{ct("依赖")}</span>
          {dependencies.length ? (
            <div className={styles.chips} data-testid="skill-detail-dependencies">
              {dependencies.map((dependency) => (
                <code key={dependency}>{dependency}</code>
              ))}
            </div>
          ) : (
            <p data-testid="skill-detail-dependencies">{ct("无")}</p>
          )}
          {status && !status.ok ? (
            <p className={styles.warning} data-testid="skill-dependency-warning">
              {ct("依赖未满足：{list}", { list: missing.join("、") || ct("未知依赖") })}
              {status.issues.length
                ? ct("（{list}）", {
                  list: status.issues.map((issue) => issue.reason).join(" / "),
                })
                : ""}
            </p>
          ) : null}
        </div>
      </div>

      {showUsage ? (
        <div className={styles.usage} data-testid="skill-detail-usage">
          <div className={styles.usageHead}>
            <b>{ct("使用记录")}</b>
            <span>
              {usage.data
                ? ct("共 {n} 次", { n: usage.data.total }) + (usage.data.lastUsedAt
                  ? ct(" · 最近 {time}", { time: formatTime(usage.data.lastUsedAt) }) : "")
                : ""}
            </span>
          </div>
          {usage.isLoading ? (
            <span className={styles.hint}>{ct("读取使用记录…")}</span>
          ) : usage.isError ? (
            <span className={styles.hint}>{ct("使用记录加载失败")}</span>
          ) : (usage.data?.items.length ?? 0) === 0 ? (
            <span className={styles.hint} data-testid="skill-usage-empty">
              {ct("尚未使用")}
            </span>
          ) : (
            <ul className={styles.usageList}>
              {usage.data!.items.map((item) => (
                <li key={item.usageId} data-testid="skill-usage-row">
                  <b>{skillUsageReasonLabel(item.reason)}</b>
                  <code>{item.turnId || "—"}</code>
                  <span>{ct("线程 {id}", { id: item.threadId || "—" })}</span>
                  <time>{formatTime(item.createdAt)}</time>
                </li>
              ))}
            </ul>
          )}
        </div>
      ) : null}
    </section>
  );
}
