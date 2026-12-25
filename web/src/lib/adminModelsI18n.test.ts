import { afterEach, describe, expect, it } from "vitest";
import { ADMIN_MODELS_EN, adminModelsText } from "./adminModelsI18n";
import { setLocale } from "./i18n";

afterEach(() => {
  setLocale("zh-CN");
});

describe("admin model-configuration catalog (D-17)", () => {
  it("has non-empty English for every entry with matching placeholders", () => {
    for (const [source, translated] of Object.entries(ADMIN_MODELS_EN)) {
      expect(translated.trim(), source).not.toBe("");
      const sourceParams = [...source.matchAll(/\{(\w+)\}/g)].map((match) => match[1]).sort();
      const targetParams = [...translated.matchAll(/\{(\w+)\}/g)].map((match) => match[1]).sort();
      expect(targetParams, source).toEqual(sourceParams);
    }
  });

  it("keeps Chinese source text for zh-CN and interpolates values", () => {
    expect(adminModelsText("可用模型池", undefined, "zh-CN")).toBe("可用模型池");
    expect(adminModelsText("已保存供应商「{name}」", { name: "Qwen" }, "en-US"))
      .toBe("Saved provider “Qwen”");
    expect(adminModelsText("{n} 个模型", { n: 4 }, "en-US")).toBe("4 models");
  });

  it("falls back to the source string for unknown keys", () => {
    expect(adminModelsText("未翻译短语", undefined, "en-US")).toBe("未翻译短语");
  });
});
