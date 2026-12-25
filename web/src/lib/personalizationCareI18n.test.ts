import { afterEach, describe, expect, it } from "vitest";
import {
  PERSONALIZATION_CARE_EN, personalizationCareText,
} from "./personalizationCareI18n";
import { setLocale } from "./i18n";

afterEach(() => {
  setLocale("zh-CN");
});

describe("personalization care page-body catalog (D-17)", () => {
  it("has non-empty English for every entry with matching placeholders", () => {
    for (const [source, translated] of Object.entries(PERSONALIZATION_CARE_EN)) {
      expect(translated.trim(), source).not.toBe("");
      const sourceParams = [...source.matchAll(/\{(\w+)\}/g)].map((match) => match[1]).sort();
      const targetParams = [...translated.matchAll(/\{(\w+)\}/g)].map((match) => match[1]).sort();
      expect(targetParams, source).toEqual(sourceParams);
    }
  });

  it("keeps Chinese source text for zh-CN and interpolates values", () => {
    expect(personalizationCareText("已发送一条主动关怀", undefined, "zh-CN")).toBe("已发送一条主动关怀");
    expect(personalizationCareText("已选：{list}", {
      list: "Schedule / Idle",
    }, "en-US")).toBe("Selected: Schedule / Idle");
    expect(personalizationCareText("模型：{model} · ", {
      model: "gpt-4o",
    }, "en-US")).toBe("Model: gpt-4o · ");
    expect(personalizationCareText("已保存 {code}", { code: "INTJ" }, "en-US")).toBe("Saved INTJ");
  });

  it("falls back to the source string for unknown keys", () => {
    expect(personalizationCareText("未翻译短语", undefined, "en-US")).toBe("未翻译短语");
  });
});
