import { describe, expect, it } from "vitest";
import type { Skill } from "@/lib/api/wire";
import { skillDisplayDescription, skillDisplayName } from "./display";

const skill = {
  skillId: "sk_1",
  name: "Canonical",
  description: "Canonical desc",
  display: {
    zh: { name: "中文名", description: "中文描述" },
    en: { name: "English name", description: "English description" },
  },
} as Skill;

describe("skill display locale selection", () => {
  it("uses the requested locale and falls back to zh/canonical", () => {
    expect(skillDisplayName(skill, "en")).toBe("English name");
    expect(skillDisplayDescription(skill, "en")).toBe("English description");
    expect(skillDisplayName(skill, "zh")).toBe("中文名");
    const onlyZh = { ...skill, display: { zh: skill.display?.zh } } as Skill;
    expect(skillDisplayName(onlyZh, "en")).toBe("中文名");
    const noDisplay = { ...skill, display: undefined } as Skill;
    expect(skillDisplayName(noDisplay, "en")).toBe("Canonical");
  });
});
