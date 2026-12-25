import { afterEach, describe, expect, it } from "vitest";
import { SHARED_UI_EN, sharedUiText } from "./sharedUiI18n";
import { setLocale } from "./i18n";

afterEach(() => {
  setLocale("zh-CN");
});

describe("shared UI component catalog (D-17)", () => {
  it("has non-empty English for every entry with matching placeholders", () => {
    for (const [source, translated] of Object.entries(SHARED_UI_EN)) {
      expect(translated.trim(), source).not.toBe("");
      const sourceParams = [...source.matchAll(/\{(\w+)\}/g)].map((match) => match[1]).sort();
      const targetParams = [...translated.matchAll(/\{(\w+)\}/g)].map((match) => match[1]).sort();
      expect(targetParams, source).toEqual(sourceParams);
    }
  });

  it("keeps Chinese source text for zh-CN and interpolates values", () => {
    expect(sharedUiText("加载中…", undefined, "zh-CN")).toBe("加载中…");
    expect(sharedUiText("操作成功", undefined, "zh-CN")).toBe("操作成功");
    expect(sharedUiText("{heading}：{message}，点击关闭", {
      heading: "Success",
      message: "Saved",
    }, "en-US")).toBe("Success: Saved. Click to close");
    expect(sharedUiText("{heading}：{message}，点击关闭", {
      heading: "成功",
      message: "已保存",
    }, "zh-CN")).toBe("成功：已保存，点击关闭");
  });

  it("falls back to the source string for unknown keys", () => {
    expect(sharedUiText("未翻译短语", undefined, "en-US")).toBe("未翻译短语");
  });
});
