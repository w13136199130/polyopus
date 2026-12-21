import { describe, expect, it } from "vitest";
import {
  TOOL_LABELS,
  categoryRank,
  toolDisplay,
  toolMeta,
  toolOrderRank,
} from "./meta";

describe("shared tool metadata", () => {
  it("serves labels, categories and fallbacks from one source", () => {
    expect(TOOL_LABELS["fs.read"]).toBe("读取文件");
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
  });
});
