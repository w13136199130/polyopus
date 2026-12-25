/** Shared SkillHub market entry card (P2-12). */

import { Button, StatusTag } from "@/components/ui";
import type { SkillMarketEntry } from "@/lib/api/wire";
import { useSkillsT } from "@/lib/skillsI18n";
import { SkillIcon } from "./SkillIcon";
import styles from "./MarketSkillCard.module.css";

export function MarketSkillCard({
  entry,
  testId,
  installTestId,
  installing,
  disabled = false,
  disabledTitle,
  compact = false,
  footerText = "安装后可在已安装技能中启停/卸载",
  onInstall,
}: {
  entry: SkillMarketEntry;
  testId: string;
  installTestId: string;
  installing: boolean;
  disabled?: boolean;
  disabledTitle?: string;
  compact?: boolean;
  footerText?: string;
  onInstall: () => void;
}) {
  const ct = useSkillsT();
  return (
    <article
      className={`${styles.card} ${compact ? styles.compact : ""}`}
      data-testid={testId}
    >
      <div className={styles.head}>
        <SkillIcon name={entry.name} emoji={entry.emoji} size={38} />
        <div className={styles.title}>
          <b>{entry.name}</b>
          <small>
            {entry.author} · v{entry.version}
            {entry.downloads > 0
              ? ct(" · {n} 次下载", { n: entry.downloads.toLocaleString() })
              : ""}
          </small>
        </div>
        <div className={styles.tags}>
          <StatusTag tone={entry.source === "hub" ? "blue" : "neutral"}>
            {entry.source === "hub" ? "SkillHub" : ct("本地")}
          </StatusTag>
          <StatusTag tone="neutral">{ct("{n} 个技能", { n: entry.skillCount })}</StatusTag>
        </div>
      </div>
      <p className={styles.description}>{entry.description || ct("暂无描述")}</p>
      {entry.skills.length ? (
        <div className={styles.skills}>{ct("包含：{list}", { list: entry.skills.join("、") })}</div>
      ) : null}
      <div className={styles.foot}>
        <span>{ct(footerText)}</span>
        <Button
          size="sm"
          data-testid={installTestId}
          loading={installing}
          disabled={disabled}
          title={disabled ? disabledTitle : undefined}
          onClick={onInstall}
        >
          {ct("安装")}
        </Button>
      </div>
    </article>
  );
}
