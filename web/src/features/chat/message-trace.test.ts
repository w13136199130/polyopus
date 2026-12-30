import { describe, expect, it } from "vitest";
import type { TraceEvent } from "@/lib/api/wire";
import {
  formatArgs, formatOutput, formatToolError, summarizeTrace, toolLabel, traceFor,
} from "./message-trace";

function event(seq: number, type: string, payload: Record<string, unknown>, turnId = "tu_1"): TraceEvent {
  return { seq, type, ts: 1000 + seq, turnId, payload };
}

describe("message-trace", () => {
  it("pairs tool start/completion and extracts duration + output", () => {
    const trace = summarizeTrace([
      event(1, "tool.started", {
        tool_call_id: "tc_1", name: "fs.read", args_preview: '{"path":"src/auth.ts"}',
      }),
      event(3, "tool.completed", {
        tool_call_id: "tc_1", output: { content: "export const x = 1" },
      }),
    ]);
    const turn = traceFor(trace, "tu_1");
    expect(turn.steps).toHaveLength(1);
    expect(turn.steps[0]).toMatchObject({
      name: "fs.read", args: "src/auth.ts", status: "ok", durationMs: 2000,
    });
    expect(turn.steps[0].output).toContain("export const x");
    expect(turn.files).toEqual([]);
  });

  it("extracts a validated FE-2 tool UI descriptor", () => {
    const trace = summarizeTrace([
      event(1, "tool.started", {
        tool_call_id: "tc_ui", name: "weather", args_preview: '{"city":"北京"}',
      }),
      event(2, "tool.completed", {
        tool_call_id: "tc_ui",
        output: {
          text: "22°C",
          ui: { api_version: 1, renderer: "weather.card", props: { temp: 22 } },
        },
      }),
    ]);
    const step = traceFor(trace, "tu_1").steps[0];
    expect(step.ui).toEqual({
      apiVersion: 1, renderer: "weather.card", props: { temp: 22 },
    });
  });

  it("ignores invalid tool UI descriptors", () => {
    const trace = summarizeTrace([
      event(1, "tool.started", {
        tool_call_id: "tc_bad_ui", name: "weather", args_preview: "{}",
      }),
      event(2, "tool.completed", {
        tool_call_id: "tc_bad_ui",
        output: { ui: { api_version: 9, renderer: "weather.card", props: {} } },
      }),
    ]);
    expect(traceFor(trace, "tu_1").steps[0].ui).toBeUndefined();
  });

  it("turns fs.write into a file change card", () => {
    const trace = summarizeTrace([
      event(1, "tool.started", {
        tool_call_id: "tc_w",
        name: "fs.write",
        args_preview: '{"path":"notes/report.md","content":"hello"}',
      }),
      event(2, "tool.completed", {
        tool_call_id: "tc_w", output: { path: "notes/report.md", bytes: 5 },
      }),
    ]);
    const turn = traceFor(trace, "tu_1");
    expect(turn.files).toEqual([{ path: "notes/report.md", bytes: 5 }]);
  });

  it("marks failed tools and keeps the error message", () => {
    const trace = summarizeTrace([
      event(1, "tool.started", {
        tool_call_id: "tc_x", name: "fs.read", args_preview: '{"path":"../secret"}',
      }),
      event(2, "tool.failed", {
        tool_call_id: "tc_x", code: "TOOL_PATH_DENIED", message: "路径越界",
      }),
    ]);
    const turn = traceFor(trace, "tu_1");
    expect(turn.steps[0].status).toBe("failed");
    expect(turn.steps[0].output).toContain("路径越界");
  });

  it("keeps an abandoned side effect indeterminate instead of failed", () => {
    const trace = summarizeTrace([
      event(1, "tool.started", {
        tool_call_id: "tc_slow", name: "fs.write", args_preview: '{"path":"a.txt"}',
      }),
      event(2, "tool.indeterminate", {
        tool_call_id: "tc_slow", code: "tool.timeout",
        message: "tool execution timed out", indeterminate: true,
      }),
    ]);
    const step = traceFor(trace, "tu_1").steps[0];
    expect(step.status).toBe("indeterminate");
    expect(step.output).toContain("tool execution timed out");
  });

  it("collects KB citations emitted for the turn", () => {
    const trace = summarizeTrace([
      event(1, "context.knowledge", {
        citations: [
          { kb: "运维手册", doc: "deploy.md", heading: "发布流程", score: -1.2 },
        ],
      }),
    ]);
    expect(traceFor(trace, "tu_1").citations).toEqual([
      { kb: "运维手册", doc: "deploy.md", heading: "发布流程", score: -1.2 },
    ]);
  });

  it("keeps the turn mode from turn.started", () => {
    const trace = summarizeTrace([
      event(1, "turn.started", { model: "fake", mode: "plan" }),
    ]);
    expect(traceFor(trace, "tu_1").mode).toBe("plan");
  });

  it("shows a subagent summary and its task instead of raw JSON", () => {
    const args = '{"agent_id":"ag_1","task":"读取 notes.txt 并总结"}';
    const trace = summarizeTrace([
      event(1, "tool.started", {
        tool_call_id: "tc_s", name: "子智能体 · 分析员", args_preview: args,
      }),
      event(2, "tool.completed", {
        tool_call_id: "tc_s",
        output: { agentName: "分析员", summary: "结论：notes.txt 写着 alpha" },
      }),
    ]);
    const turn = traceFor(trace, "tu_1");
    expect(turn.steps[0].args).toBe("读取 notes.txt 并总结");
    expect(turn.steps[0].output).toBe("结论：notes.txt 写着 alpha");
  });

  it("nests child tools under the delegation step", () => {
    const trace = summarizeTrace([
      event(1, "tool.started", {
        tool_call_id: "tc_d", name: "子智能体 · 分析员",
        args_preview: '{"agent_id":"ag_1","task":"读 notes.txt"}',
      }),
      event(2, "subagent.started", {
        tool_call_id: "tc_d", agent_name: "分析员", model: "child-model",
      }),
      event(3, "tool.started", {
        tool_call_id: "tc_d_sub1_0", name: "子智能体 · fs.read",
        args_preview: '{"path":"notes.txt"}',
      }),
      event(4, "tool.completed", {
        tool_call_id: "tc_d_sub1_0", output: { content: "alpha" },
      }),
      event(5, "subagent.completed", {
        tool_call_id: "tc_d", agent_name: "分析员", rounds: 2,
        usage: { input_tokens: 12, output_tokens: 4 },
      }),
      event(6, "tool.completed", {
        tool_call_id: "tc_d", output: { summary: "结论：alpha" },
      }),
    ]);
    const turn = traceFor(trace, "tu_1");
    expect(turn.steps).toHaveLength(1);
    expect(turn.steps[0].output).toBe("结论：alpha");
    expect(turn.steps[0].subagent).toEqual({
      name: "分析员", model: "child-model", rounds: 2,
      inputTokens: 12, outputTokens: 4,
    });
    expect(turn.steps[0].children).toHaveLength(1);
    expect(turn.steps[0].children?.[0].name).toBe("子智能体 · fs.read");
    expect(turn.steps[0].children?.[0].output).toContain("alpha");
  });

  it("discards tool steps from earlier edit/regenerate attempts of the same turn", () => {
    const trace = summarizeTrace([
      event(1, "turn.started", { model: "deepseek-flash", mode: "act" }),
      event(2, "tool.started", {
        tool_call_id: "old_tc", name: "skill.read", args_preview: '{"slug":"sk_old"}',
      }),
      event(3, "tool.failed", {
        tool_call_id: "old_tc", code: "tool_disabled", message: "tool_disabled",
      }),
      event(4, "tool.started", {
        tool_call_id: "old_list", name: "fs.list", args_preview: "{}",
      }),
      event(5, "tool.completed", { tool_call_id: "old_list", output: { items: [] } }),
      event(6, "turn.finished", { status: "completed", finish_reason: "stop" }),
      event(7, "turn.requeued", { reason: "edit" }),
      event(8, "turn.started", { model: "deepseek-flash", mode: "act" }),
      event(9, "tool.started", {
        tool_call_id: "new_list", name: "fs.list", args_preview: "{}",
      }),
      event(10, "tool.completed", { tool_call_id: "new_list", output: { items: [] } }),
      event(11, "turn.finished", { status: "completed", finish_reason: "stop" }),
    ]);
    const turn = traceFor(trace, "tu_1");
    expect(turn.steps).toHaveLength(1);
    expect(turn.steps[0]).toMatchObject({ id: "new_list", name: "fs.list", status: "ok" });
    expect(turn.finished).toBe(true);
    expect(turn.durationMs).toBe(3000);
  });

  it("renders fs.list with a readable Chinese label, path and folder summary", () => {
    const trace = summarizeTrace([
      event(1, "tool.started", {
        tool_call_id: "tc_list", name: "fs.list", args_preview: "{}",
      }),
      event(2, "tool.completed", {
        tool_call_id: "tc_list",
        output: {
          path: ".",
          items: [
            { name: "notes", path: "notes", type: "dir", size: 0 },
            { name: "outputs", path: "outputs", type: "dir", size: 0 },
            { name: "hello.md", path: "hello.md", type: "file", size: 22 },
          ],
          truncated: false,
        },
      }),
    ]);
    const step = traceFor(trace, "tu_1").steps[0];
    expect(toolLabel("fs.list")).toBe("列出目录");
    expect(toolLabel("fs.grep")).toBe("搜索内容");
    expect(toolLabel("fs.read", "en")).toBe("Read file");
    expect(step.args).toBe("根目录");
    expect(step.output).toContain("位置：根目录");
    expect(step.output).toContain("notes/（文件夹）");
    expect(step.output).toContain("hello.md（22 B）");
    expect(step.output).not.toContain('"items"');
    expect(formatArgs("fs.list", '{"path":"notes"}')).toBe("notes");
    expect(formatArgs("fs.grep", '{"pattern":"TODO","path":"outputs"}'))
      .toBe("“TODO” · outputs");
    expect(formatOutput("fs.write", { path: "outputs/a.py", bytes: 1024 }))
      .toContain("已写入 outputs/a.py");
    expect(formatToolError("tool_disabled")).toBe("该工具当前未启用");
  });

  it("formatArgs prefers the path and trims unknown payloads", () => {
    expect(formatArgs("fs.read", '{"path":"a.txt"}')).toBe("a.txt");
    expect(formatArgs("shell.exec", `{"cmd":"${"x".repeat(120)}"}`)).toHaveLength(81);
  });
});
