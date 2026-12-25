import { afterEach, describe, expect, it } from "vitest";
import { ADMIN_OPS_EN, adminOpsText } from "./adminOpsI18n";
import { setLocale } from "./i18n";

afterEach(() => {
  setLocale("zh-CN");
});

describe("admin ops page-body catalog (D-17)", () => {
  it("has non-empty English for every entry with matching placeholders", () => {
    for (const [source, translated] of Object.entries(ADMIN_OPS_EN)) {
      expect(translated.trim(), source).not.toBe("");
      const sourceParams = [...source.matchAll(/\{(\w+)\}/g)].map((match) => match[1]).sort();
      const targetParams = [...translated.matchAll(/\{(\w+)\}/g)].map((match) => match[1]).sort();
      expect(targetParams, source).toEqual(sourceParams);
    }
  });

  it("keeps Chinese source text for zh-CN and interpolates values", () => {
    expect(adminOpsText("已安装插件", undefined, "zh-CN")).toBe("已安装插件");
    expect(adminOpsText("已重新加载 {n} 个插件", { n: 3 }, "en-US")).toBe("Reloaded 3 plugins");
    expect(adminOpsText("已更新存储后端 {name}", {
      name: "prod",
    }, "en-US")).toBe("Storage backend prod updated");
  });

  it("falls back to the source string for unknown keys", () => {
    expect(adminOpsText("未翻译短语", undefined, "en-US")).toBe("未翻译短语");
  });
});
