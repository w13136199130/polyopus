import { afterEach, describe, expect, it } from "vitest";
import { KNOWLEDGE_EN, knowledgeText } from "./knowledgeI18n";
import { setLocale } from "./i18n";

afterEach(() => {
  setLocale("zh-CN");
});

describe("knowledge page-body catalog (D-17)", () => {
  it("has non-empty English for every entry with matching placeholders", () => {
    for (const [source, translated] of Object.entries(KNOWLEDGE_EN)) {
      expect(translated.trim(), source).not.toBe("");
      const sourceParams = [...source.matchAll(/\{(\w+)\}/g)].map((match) => match[1]).sort();
      const targetParams = [...translated.matchAll(/\{(\w+)\}/g)].map((match) => match[1]).sort();
      expect(targetParams, source).toEqual(sourceParams);
    }
  });

  it("keeps Chinese source text for zh-CN and interpolates values", () => {
    expect(knowledgeText("知识库设置", undefined, "zh-CN")).toBe("知识库设置");
    expect(knowledgeText("已上传 {n} 个文档", { n: 3 }, "en-US")).toBe("Uploaded 3 documents");
    expect(knowledgeText("{docs} 个文档 · {chunks} 切片", {
      docs: 2,
      chunks: 9,
    }, "en-US")).toBe("2 documents · 9 chunks");
  });

  it("falls back to the source string for unknown keys", () => {
    expect(knowledgeText("未翻译短语", undefined, "en-US")).toBe("未翻译短语");
  });
});
