import { afterEach, describe, expect, it } from "vitest";
import {
  PERSONALIZATION_SKILLS_EN, personalizationSkillsText,
} from "./personalizationSkillsI18n";
import { setLocale } from "./i18n";

afterEach(() => {
  setLocale("zh-CN");
});

describe("personalization skills/subagents panel catalog (D-17)", () => {
  it("has non-empty English for every entry with matching placeholders", () => {
    for (const [source, translated] of Object.entries(PERSONALIZATION_SKILLS_EN)) {
      expect(translated.trim(), source).not.toBe("");
      const sourceParams = [...source.matchAll(/\{(\w+)\}/g)].map((match) => match[1]).sort();
      const targetParams = [...translated.matchAll(/\{(\w+)\}/g)].map((match) => match[1]).sort();
      expect(targetParams, source).toEqual(sourceParams);
    }
  });

  it("keeps Chinese source text for zh-CN and interpolates values", () => {
    expect(personalizationSkillsText("查看技能", undefined, "zh-CN")).toBe("查看技能");
    expect(personalizationSkillsText("已安装「{name}」（{n} 个技能）", {
      name: "Ops",
      n: 4,
    }, "en-US")).toBe("Installed “Ops” (4 skills)");
    expect(personalizationSkillsText("共 {n} 个技能包", { n: 3 }, "en-US"))
      .toBe("3 skill packs");
  });

  it("falls back to the source string for unknown keys", () => {
    expect(personalizationSkillsText("未翻译短语", undefined, "en-US"))
      .toBe("未翻译短语");
  });
});
