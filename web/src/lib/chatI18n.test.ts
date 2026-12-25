import { afterEach, describe, expect, it } from "vitest";
import { CHAT_EN, chatText } from "./chatI18n";
import { setLocale } from "./i18n";

afterEach(() => {
  setLocale("zh-CN");
});

describe("chat page-body catalog (D-17)", () => {
  it("has non-empty English for every entry with matching placeholders", () => {
    for (const [source, translated] of Object.entries(CHAT_EN)) {
      expect(translated.trim(), source).not.toBe("");
      const sourceParams = [...source.matchAll(/\{(\w+)\}/g)].map((match) => match[1]).sort();
      const targetParams = [...translated.matchAll(/\{(\w+)\}/g)].map((match) => match[1]).sort();
      expect(targetParams, source).toEqual(sourceParams);
    }
  });

  it("keeps Chinese source text for zh-CN and interpolates values", () => {
    expect(chatText("发送失败，请稍后重试", undefined, "zh-CN")).toBe("发送失败，请稍后重试");
    expect(chatText("已压缩上下文：{before} → {after} tokens", {
      before: 900,
      after: 300,
    }, "zh-CN")).toBe("已压缩上下文：900 → 300 tokens");
    expect(chatText("已导出 {filename}", { filename: "chat.md" }, "en-US"))
      .toBe("Exported chat.md");
    expect(chatText("选择会话 {title}", { title: "Release" }, "en-US"))
      .toBe("Select chat Release");
  });

  it("falls back to the source string for unknown keys", () => {
    expect(chatText("未翻译短语", undefined, "en-US")).toBe("未翻译短语");
  });
});
