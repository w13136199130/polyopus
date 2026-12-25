import { afterEach, describe, expect, it } from "vitest";
import { OPERATIONS_EN, operationsText } from "./operationsI18n";
import { setLocale } from "./i18n";

afterEach(() => {
  setLocale("zh-CN");
});

describe("operations page-body catalog (D-17)", () => {
  it("has non-empty English for every entry with matching placeholders", () => {
    for (const [source, translated] of Object.entries(OPERATIONS_EN)) {
      expect(translated.trim(), source).not.toBe("");
      const sourceParams = [...source.matchAll(/\{(\w+)\}/g)].map((match) => match[1]).sort();
      const targetParams = [...translated.matchAll(/\{(\w+)\}/g)].map((match) => match[1]).sort();
      expect(targetParams, source).toEqual(sourceParams);
    }
  });

  it("keeps Chinese source text for zh-CN and interpolates values", () => {
    expect(operationsText("创建定时任务", undefined, "zh-CN")).toBe("创建定时任务");
    expect(operationsText("已创建「{name}」", { name: "Daily check" }, "en-US"))
      .toBe("Created “Daily check”");
    expect(operationsText("{n} 天", { n: 30 }, "en-US")).toBe("30 days");
    expect(operationsText("最近 {n} 天 · {view}", {
      n: 30,
      view: operationsText("按模型", undefined, "en-US"),
    }, "en-US")).toBe("Last 30 days · By model");
  });

  it("falls back to the source string for unknown keys", () => {
    expect(operationsText("未翻译短语", undefined, "en-US")).toBe("未翻译短语");
  });
});
