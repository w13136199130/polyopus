import type { ReactNode } from "react";
import type { Skill } from "@/lib/api/wire";

export interface SkillForm {
  name: string;
  description: string;
  emoji: string;
  content: string;
  version: string;
  dependencies: string;
  displayNameZh: string;
  displayDescriptionZh: string;
  displayNameEn: string;
  displayDescriptionEn: string;
  metadata: Array<{ key: string; value: string }>;
}

export const EMPTY_SKILL: SkillForm = {
  name: "", description: "", emoji: "", content: "",
  version: "", dependencies: "",
  displayNameZh: "", displayDescriptionZh: "",
  displayNameEn: "", displayDescriptionEn: "",
  metadata: [],
};

export function dependencyTokens(value: string): string[] {
  return value
    .split(/[,，;；\n]+/)
    .map((item) => item.trim())
    .filter(Boolean);
}

export const SKILL_EMOJIS = [
  "🧠", "🔧", "📊", "📝", "🔍", "🚀", "🛡️", "🌐", "⚙️", "📦", "💡", "🤖",
  "🧩", "🛠️", "📚", "📈", "📉", "🗂️", "🗒️", "🧾", "🧮", "🧪", "🧬", "🧭",
  "🗺️", "📡", "🛰️", "💻", "🖥️", "📱", "🔐", "🔑", "🧹", "🧯", "🚨", "✅",
  "⏱️", "📅", "📌", "🎯", "🧵", "🪄", "🎨", "🎬", "🎧", "🗣️", "🌍", "☁️",
  "🗄️", "🧱", "🔗", "🦾", "🔬", "🧰", "📎", "🏷️", "📋", "🔔", "🧿",
];

export type DisplayLocale = "zh" | "en";

export type PolishField =
  | "description"
  | "displayName"
  | "displayDescription"
  | "content";

export type AiButtonRenderer = (
  key: string,
  field: PolishField,
  locale: DisplayLocale,
  text: string,
  apply: (value: string) => void,
) => ReactNode;

export function skillToForm(skill: Skill): SkillForm {
  return {
    name: skill.name,
    description: skill.description,
    emoji: skill.emoji,
    content: skill.content ?? "",
    version: skill.version ?? "",
    dependencies: (skill.dependencies ?? []).join("\n"),
    displayNameZh: skill.display?.zh?.name ?? "",
    displayDescriptionZh: skill.display?.zh?.description ?? "",
    displayNameEn: skill.display?.en?.name ?? "",
    displayDescriptionEn: skill.display?.en?.description ?? "",
    metadata: Object.entries(skill.metadata ?? {}).map(([key, value]) => ({
      key, value,
    })),
  };
}
