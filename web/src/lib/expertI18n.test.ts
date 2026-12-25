import { afterEach, describe, expect, it } from "vitest";
import { EXPERT_EN, expertText } from "./expertI18n";
import { setLocale } from "./i18n";

afterEach(() => {
  setLocale("zh-CN");
});

describe("experts page-body catalog (D-17)", () => {
  it("has non-empty English for every entry with matching placeholders", () => {
    for (const [source, translated] of Object.entries(EXPERT_EN)) {
      expect(translated.trim(), source).not.toBe("");
      const sourceParams = [...source.matchAll(/\{(\w+)\}/g)].map((match) => match[1]).sort();
      const targetParams = [...translated.matchAll(/\{(\w+)\}/g)].map((match) => match[1]).sort();
      expect(targetParams, source).toEqual(sourceParams);
    }
  });

  it("keeps Chinese source text for zh-CN and interpolates values", () => {
    expect(expertText("发布新版本", undefined, "zh-CN")).toBe("发布新版本");
    expect(expertText("已发布 {name} v{version}", {
      name: "Release checker",
      version: 3,
    }, "en-US")).toBe("Published Release checker v3");
    expect(expertText("共 {n} 个专家", { n: 5 }, "en-US")).toBe("5 experts");
  });

  it("falls back to the source string for unknown keys", () => {
    expect(expertText("未翻译短语", undefined, "en-US")).toBe("未翻译短语");
  });
});
