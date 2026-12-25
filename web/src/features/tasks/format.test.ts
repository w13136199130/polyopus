import { afterEach, describe, expect, it } from "vitest";
import { setLocale } from "@/lib/i18n";
import {
  approvalQuestion,
  canWriteTicket,
  formatFact,
  formatSummary,
  isSharedReadOnlyTicket,
} from "./format";

afterEach(() => setLocale("zh-CN"));

describe("task ownership helpers", () => {
  it("lets the creator write and marks shared viewers read-only", () => {
    const row = { ownerId: "alice", assigneeId: null };
    expect(canWriteTicket(row, "alice", false)).toBe(true);
    expect(canWriteTicket(row, "bob", false)).toBe(false);
    expect(isSharedReadOnlyTicket(row, "bob")).toBe(true);
    expect(isSharedReadOnlyTicket(row, "alice")).toBe(false);
  });

  it("keeps the assignee write exception", () => {
    const row = { ownerId: "alice", assigneeId: "bob" };
    expect(canWriteTicket(row, "bob", false)).toBe(true);
    expect(isSharedReadOnlyTicket(row, "bob")).toBe(false);
  });

  it("only lets admins write unowned system tickets", () => {
    const row = { ownerId: null, assigneeId: null };
    expect(canWriteTicket(row, "admin", true)).toBe(true);
    expect(canWriteTicket(row, "bob", false)).toBe(false);
    expect(isSharedReadOnlyTicket(row, "bob")).toBe(false);
  });
});

describe("task text localization (D-17)", () => {
  it("formats report summaries and approval questions in the active locale", () => {
    expect(formatSummary("执行 completed（1047 tokens / 5457 micros）"))
      .toBe("执行完成 · 1,047 tokens · ¥0.01");
    setLocale("en-US");
    expect(formatSummary("执行 completed（1047 tokens / 5457 micros）"))
      .toBe("Completed · 1,047 tokens · ¥0.01");
    expect(formatSummary("执行 waiting_approval（0 tokens / 0 micros）", true))
      .toBe("Approval timed out; task ended");
    expect(formatFact("total_tokens", 12).label).toBe("Tokens");
    expect(formatFact("cost_micros", 34).label).toBe("Cost");
    expect(approvalQuestion({
      kind: "approval",
      payload: {
        actions: [{
          tool: "fs.write",
          tool_label: "fs.write",
          args_preview: JSON.stringify({ path: "out.txt" }),
        }],
      },
    })).toBe("Allow writing out.txt?");
  });
});
