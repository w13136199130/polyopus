/** Shared SkillHub market entry card (P2-12). */

import { Button, StatusTag } from "@/components/ui";
import type { SkillMarketEntry } from "@/lib/api/wire";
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
              ? ` · ${entry.downloads.toLocaleString()} 次下载`
              : ""}
          </small>
        </div>
        <div className={styles.tags}>
          <StatusTag tone={entry.source === "hub" ? "blue" : "neutral"}>
            {entry.source === "hub" ? "SkillHub" : "本地"}
          </StatusTag>
          <StatusTag tone="neutral">{entry.skillCount} 个技能</StatusTag>
        </div>
      </div>
      <p className={styles.description}>{entry.description || "暂无描述"}</p>
      {entry.skills.length ? (
        <div className={styles.skills}>包含：{entry.skills.join("、")}</div>
      ) : null}
      <div className={styles.foot}>
        <span>{footerText}</span>
        <Button
          size="sm"
          data-testid={installTestId}
          loading={installing}
          disabled={disabled}
          title={disabled ? disabledTitle : undefined}
          onClick={onInstall}
        >
          安装
        </Button>
      </div>
    </article>
  );
}
