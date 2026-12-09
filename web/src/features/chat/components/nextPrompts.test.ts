import { describe, expect, it } from "vitest";
import { followUpPrompts } from "./nextPrompts";

describe("followUpPrompts", () => {
  it("does not invent suggestions for a plain answer", () => {
    expect(followUpPrompts("你好，很高兴见到你。")).toEqual([]);
  });

  it("suggests code follow-ups only when code is mentioned", () => {
    expect(followUpPrompts("这是一个函数：\n```ts\nconst a = 1;\n```"))
      .toEqual(["解释这段代码", "补一个回归测试"]);
  });

  it("uses trace evidence for citations, steps and files", () => {
    expect(followUpPrompts("答案", { citations: [{}] }))
      .toEqual(["列出引用来源"]);
    expect(followUpPrompts("", { steps: [{}] }))
      .toEqual(["总结执行步骤"]);
    expect(followUpPrompts("", { files: [{}] }))
      .toEqual(["说明产物怎么用"]);
  });
});
