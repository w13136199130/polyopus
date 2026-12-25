import type { Skill } from "@/lib/api/wire";
import { skillsText } from "@/lib/skillsI18n";

/** Display fields prefer the requested locale, then zh, then canonical text. */
export function skillDisplayName(
  skill: Skill, locale: "zh" | "en" = "zh",
): string {
  return skill.display?.[locale]?.name || skill.display?.zh?.name || skill.name;
}

export function skillDisplayDescription(
  skill: Skill, locale: "zh" | "en" = "zh",
): string {
  return skill.display?.[locale]?.description
    || skill.display?.zh?.description
    || skill.description;
}

const REASON_LABELS: Record<string, string> = {
  "skill.read": "按需读取",
  legacy_prompt: "兼容全文注入",
};

export function skillUsageReasonLabel(reason: string): string {
  return skillsText(REASON_LABELS[reason] ?? reason);
}
