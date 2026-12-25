import { afterEach, describe, expect, it } from "vitest";
import {
  PERSONALIZATION_MEMORY_EN, personalizationMemoryText,
} from "./personalizationMemoryI18n";
import { setLocale } from "./i18n";

afterEach(() => {
  setLocale("zh-CN");
});

describe("personalization memory page-body catalog (D-17)", () => {
  it("has non-empty English for every entry with matching placeholders", () => {
    for (const [source, translated] of Object.entries(PERSONALIZATION_MEMORY_EN)) {
      expect(translated.trim(), source).not.toBe("");
      const sourceParams = [...source.matchAll(/\{(\w+)\}/g)]
        .map((match) => match[1]).sort();
      const targetParams = [...translated.matchAll(/\{(\w+)\}/g)]
        .map((match) => match[1]).sort();
      expect(targetParams, source).toEqual(sourceParams);
    }
  });

  it("keeps Chinese source text for zh-CN and interpolates values", () => {
    expect(personalizationMemoryText("记忆概览", undefined, "zh-CN"))
      .toBe("记忆概览");
    expect(personalizationMemoryText("已重建 {n} 个主题", { n: 3 }, "zh-CN"))
      .toBe("已重建 3 个主题");
    expect(personalizationMemoryText("已重建 {n} 个主题", { n: 3 }, "en-US"))
      .toBe("Rebuilt 3 topics");
    expect(personalizationMemoryText("共 {n} 条会话", { n: 7 }, "en-US"))
      .toBe("7 chats in total");
    expect(personalizationMemoryText("召回方式：{label}", {
      label: "Keyword recall",
    }, "en-US")).toBe("Recall mode: Keyword recall");
  });

  it("falls back to the source string for unknown keys", () => {
    expect(personalizationMemoryText("未翻译短语", undefined, "en-US"))
      .toBe("未翻译短语");
  });
});
