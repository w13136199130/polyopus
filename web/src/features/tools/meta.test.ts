import { describe, expect, it } from "vitest";
import {
  TOOL_LABELS,
  TOOL_LABELS_EN,
  categoryRank,
  toolDisplay,
  toolMeta,
  toolOrderRank,
} from "./meta";

describe("shared tool metadata", () => {
  it("serves labels, categories and fallbacks from one source", () => {
    expect(TOOL_LABELS["fs.read"]).toBe("读取文件");
    expect(TOOL_LABELS_EN["fs.read"]).toBe("Read file");
    expect(Object.keys(TOOL_LABELS_EN).sort()).toEqual(
      Object.keys(TOOL_LABELS).sort(),
    );
    expect(toolMeta("fs.read", "builtin")).toMatchObject({
      label: "读取文件",
      category: "文件与终端",
    });
    expect(toolMeta("plugin.demo.echo", "plugin")).toMatchObject({
      label: "plugin.demo.echo",
      category: "插件工具",
    });
    expect(toolDisplay({ toolKey: "fs.read" }).label).toBe("读取文件");
    expect(toolDisplay({
      toolKey: "plugin.demo.echo",
      description: "echo",
    })).toEqual({ label: "插件工具 · demo", id: "echo" });
    expect(toolOrderRank("fs.read")).toBeLessThan(toolOrderRank("time.now"));
    expect(categoryRank("文件与终端")).toBeLessThan(categoryRank("其他"));
    expect(toolMeta("web.fetch", "builtin")).toMatchObject({
      label: "读取网页", category: "网页与浏览器",
    });
    expect(toolMeta("memory.search", "builtin")).toMatchObject({
      label: "检索记忆", category: "记忆",
    });
    expect(toolMeta("knowledge.search", "builtin")).toMatchObject({
      label: "检索知识库", category: "知识库",
    });
    expect(toolMeta("cron.run_now", "builtin")).toMatchObject({
      label: "立即执行定时任务", category: "定时任务",
    });
    expect(toolMeta("agent.list", "builtin")).toMatchObject({
      label: "列出专家", category: "多专家",
    });
  });
});
