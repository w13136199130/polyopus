import type { Skill } from "@/lib/api/wire";

/** Display fields prefer zh, then the canonical name/description. */
export function skillDisplayName(skill: Skill): string {
  return skill.display?.zh?.name || skill.name;
}

export function skillDisplayDescription(skill: Skill): string {
  return skill.display?.zh?.description || skill.description;
}

const REASON_LABELS: Record<string, string> = {
  "skill.read": "按需读取",
  legacy_prompt: "兼容全文注入",
};

export function skillUsageReasonLabel(reason: string): string {
  return REASON_LABELS[reason] ?? reason;
}
