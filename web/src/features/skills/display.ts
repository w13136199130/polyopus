import type { Skill } from "@/lib/api/wire";

/** Display fields prefer zh, then the canonical name/description. */
export function skillDisplayName(skill: Skill): string {
  return skill.display?.zh?.name || skill.name;
}

export function skillDisplayDescription(skill: Skill): string {
  return skill.display?.zh?.description || skill.description;
}
