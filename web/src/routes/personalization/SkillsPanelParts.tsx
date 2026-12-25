/** Presentational helpers for the personalization skills panel. */

import type { ReactNode } from "react";
import { Button, StatusTag } from "@/components/ui";
import type { Skill } from "@/lib/api/wire";
import { ApiError } from "@/lib/api/client";
import { getLocale, type Locale } from "@/lib/i18n";
import {
  personalizationSkillsText, usePersonalizationSkillsT,
} from "@/lib/personalizationSkillsI18n";
import { SkillIcon } from "@/features/skills/SkillIcon";
import {
  skillDisplayDescription, skillDisplayName,
} from "@/features/skills/display";
import styles from "./PersonalizationPage.module.css";

export type SkillSub = "installed" | "builtin" | "market" | "packs";
export type MarketCategory = "recommended" | "trending" | "downloads" | "newest";

export const SUB_TABS: Array<[SkillSub, string]> = [
  ["installed", "已安装技能"],
  ["builtin", "内置技能"],
  ["market", "技能市场"],
  ["packs", "技能包"],
];

export const MARKET_CATEGORIES: Array<[MarketCategory, string]> = [
  ["recommended", "为你推荐"],
  ["trending", "近期飙升"],
  ["downloads", "下载热榜"],
  ["newest", "最近上新"],
];

/** O-24: only SkillHub exposes real trend/download telemetry. */
export function marketCategoriesFor(
  statsSource?: "none" | "hub" | null,
): Array<[MarketCategory, string]> {
  if (statsSource === "hub") return MARKET_CATEGORIES;
  return MARKET_CATEGORIES.filter(
    ([key]) => key === "recommended" || key === "newest",
  );
}

export function ReadonlyField({
  label, value, testId, mono, multiline, action,
}: {
  label: string;
  value: string;
  testId?: string;
  mono?: boolean;
  multiline?: boolean;
  action?: ReactNode;
}) {
  return (
    <div className={styles.skillField}>
      <div className={styles.skillFieldHead}>
        <span className={styles.skillFieldLabel}>{label}</span>
        {action}
      </div>
      <div
        className={`${styles.skillFieldValue} ${mono ? styles.skillFieldMono : ""} ${
          multiline ? styles.skillFieldMultiline : ""
        }`}
        data-testid={testId}
      >
        {value || "—"}
      </div>
    </div>
  );
}

export function skillActionError(
  cause: unknown,
  locale: Locale = getLocale(),
): string {
  if (cause instanceof ApiError && cause.code === "SKILL_DEPENDENCY_MISSING") {
    const raw = cause.details.missingDependencies;
    const missing = Array.isArray(raw)
      ? raw.map((item) => String(item)).filter(Boolean)
      : [];
    if (missing.length) {
      return personalizationSkillsText(
        "依赖缺失：{list}",
        { list: missing.join(locale === "en-US" ? ", " : "、") },
        locale,
      );
    }
  }
  return cause instanceof Error
    ? personalizationSkillsText(
      "操作失败：{message}", { message: cause.message }, locale,
    )
    : personalizationSkillsText("操作失败", undefined, locale);
}

export function SkillCard({
  skill, builtin, onOpen, onToggle, onDelete, deleteLabel, selectable, selected,
  onSelect,
}: {
  skill: Skill;
  builtin: boolean;
  onOpen: () => void;
  onToggle: (enabled: boolean) => void;
  onDelete?: () => void;
  /** "移除" for assembly drafts, "卸载" for this expert's installed list. */
  deleteLabel?: string;
  selectable?: boolean;
  selected?: boolean;
  onSelect?: (selected: boolean) => void;
}) {
  const ct = usePersonalizationSkillsT();
  const enabled = skill.enabled !== false;
  return (
    <article
      className={`${styles.skillCard} ${!enabled ? styles.builtinOff : ""}`}
      data-testid={builtin ? "builtin-skill-card" : "installed-skill-card"}
      role="button"
      tabIndex={0}
      onClick={onOpen}
      onKeyDown={(event) => {
        if (event.key === "Enter" || event.key === " ") onOpen();
      }}
    >
      <div className={styles.skillCardHead}>
        {selectable ? (
          <label
            className={styles.skillSelect}
            onClick={(event) => event.stopPropagation()}
          >
            <input
              type="checkbox"
              data-testid="agent-skill-check"
              aria-label={skillDisplayName(skill)}
              checked={Boolean(selected)}
              onChange={(event) => onSelect?.(event.target.checked)}
            />
          </label>
        ) : null}
        <SkillIcon name={skillDisplayName(skill)} emoji={skill.emoji} size={38} />
        <div className={styles.skillCardTitle}>
          <b>{skillDisplayName(skill)}</b>
          <div className={styles.skillCardTags}>
            <StatusTag tone="neutral">{ct(builtin ? "内置" : "技能包")}</StatusTag>
            <StatusTag tone={enabled ? "green" : "neutral"}>
              {ct(enabled ? "已启用" : "已停用")}
            </StatusTag>
            {selectable && selected ? (
              <StatusTag tone="blue">{ct("已装配")}</StatusTag>
            ) : null}
          </div>
        </div>
      </div>
      <p className={styles.skillCardDesc}>
        {skillDisplayDescription(skill) || ct("暂无描述")}
      </p>
      <div className={styles.skillCardFoot}>
        <Button
          size="sm"
          variant="ghost"
          data-testid={builtin ? "builtin-skill-detail" : "installed-skill-detail"}
          onClick={(event) => {
            event.stopPropagation();
            onOpen();
          }}
        >
          {ct("查看详情")}
        </Button>
        <span className={styles.spacer} />
        <Button
          size="sm"
          variant={enabled ? "outline" : "primary"}
          data-testid={`${builtin ? "builtin" : "installed"}-toggle-${skill.skillId}`}
          onClick={(event) => {
            event.stopPropagation();
            onToggle(!enabled);
          }}
        >
          {ct(enabled ? "停用" : "启用")}
        </Button>
        {onDelete ? (
          <Button
            size="sm"
            variant="outlineDanger"
            data-testid={`installed-delete-${skill.skillId}`}
            onClick={(event) => {
              event.stopPropagation();
              onDelete();
            }}
          >
            {deleteLabel ?? ct(selectable ? "移除" : "卸载")}
          </Button>
        ) : null}
      </div>
    </article>
  );
}

