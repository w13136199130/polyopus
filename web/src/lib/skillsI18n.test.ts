import { afterEach, describe, expect, it } from "vitest";
import { SKILLS_EN, skillsText } from "./skillsI18n";
import { setLocale } from "./i18n";

afterEach(() => {
  setLocale("zh-CN");
});

describe("skills page-body catalog (D-17)", () => {
  it("has non-empty English for every entry with matching placeholders", () => {
    for (const [source, translated] of Object.entries(SKILLS_EN)) {
      expect(translated.trim(), source).not.toBe("");
      const sourceParams = [...source.matchAll(/\{(\w+)\}/g)].map((match) => match[1]).sort();
      const targetParams = [...translated.matchAll(/\{(\w+)\}/g)].map((match) => match[1]).sort();
      expect(targetParams, source).toEqual(sourceParams);
    }
  });

  it("keeps Chinese source text for zh-CN and interpolates values", () => {
    expect(skillsText("技能包列表", undefined, "zh-CN")).toBe("技能包列表");
    expect(skillsText("已导入「{name}」（{n} 个技能）", {
      name: "Ops",
      n: 4,
    }, "en-US")).toBe("Imported “Ops” (4 skills)");
    expect(skillsText("共 {n} 个技能", { n: 2 }, "en-US")).toBe("2 skills");
  });

  it("falls back to the source string for unknown keys", () => {
    expect(skillsText("未翻译短语", undefined, "en-US")).toBe("未翻译短语");
  });
});
