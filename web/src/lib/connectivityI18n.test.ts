import { afterEach, describe, expect, it } from "vitest";
import { CONNECTIVITY_EN, connectivityText } from "./connectivityI18n";
import { setLocale } from "./i18n";

afterEach(() => {
  setLocale("zh-CN");
});

describe("connectivity page-body catalog (D-17)", () => {
  it("has non-empty English for every entry with matching placeholders", () => {
    for (const [source, translated] of Object.entries(CONNECTIVITY_EN)) {
      expect(translated.trim(), source).not.toBe("");
      const sourceParams = [...source.matchAll(/\{(\w+)\}/g)].map((match) => match[1]).sort();
      const targetParams = [...translated.matchAll(/\{(\w+)\}/g)].map((match) => match[1]).sort();
      expect(targetParams, source).toEqual(sourceParams);
    }
  });

  it("keeps Chinese source text for zh-CN and interpolates values", () => {
    expect(connectivityText("校验配置", undefined, "zh-CN")).toBe("校验配置");
    expect(connectivityText("已创建连接 {name}", {
      name: "GitHub",
    }, "en-US")).toBe("Created connection GitHub");
    expect(connectivityText("已导入 {n} 个 OpenAPI 工具", { n: 3 }, "en-US"))
      .toBe("Imported 3 OpenAPI tools");
  });

  it("falls back to the source string for unknown keys", () => {
    expect(connectivityText("未翻译短语", undefined, "en-US")).toBe("未翻译短语");
  });
});
