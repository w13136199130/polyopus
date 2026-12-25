import { afterEach, describe, expect, it } from "vitest";
import {
  PERSONALIZATION_SHELL_EN,
  personalizationShellText,
} from "./personalizationShellI18n";
import { setLocale } from "./i18n";

afterEach(() => {
  setLocale("zh-CN");
});

describe("personalization shell page-body catalog (D-17)", () => {
  it("has non-empty English for every entry with matching placeholders", () => {
    for (const [source, translated] of Object.entries(PERSONALIZATION_SHELL_EN)) {
      expect(translated.trim(), source).not.toBe("");
      const sourceParams = [...source.matchAll(/\{(\w+)\}/g)]
        .map((match) => match[1]).sort();
      const targetParams = [...translated.matchAll(/\{(\w+)\}/g)]
        .map((match) => match[1]).sort();
      expect(targetParams, source).toEqual(sourceParams);
    }
  });

  it("keeps Chinese source text for zh-CN and interpolates values", () => {
    expect(personalizationShellText("配置操作", undefined, "zh-CN"))
      .toBe("配置操作");
    expect(personalizationShellText("已启用 {count} / {total}", {
      count: 2,
      total: 5,
    }, "en-US")).toBe("Enabled 2 / 5");
    expect(personalizationShellText("已重置 {module}（清理 {n} 项）", {
      module: "Skills",
      n: 3,
    }, "en-US")).toBe("Reset Skills (3 items cleared)");
    expect(personalizationShellText("已启用 {count} / {total}", {
      count: 2,
      total: 5,
    }, "zh-CN")).toBe("已启用 2 / 5");
  });

  it("falls back to the source string for unknown keys", () => {
    expect(personalizationShellText("未翻译短语", undefined, "en-US"))
      .toBe("未翻译短语");
  });
});
