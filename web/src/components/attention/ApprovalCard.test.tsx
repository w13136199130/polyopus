import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { ApprovalCard } from "./ApprovalCard";
import type { AttentionItem } from "@/lib/api/wire";

function attentionFixture(payload: Record<string, unknown>): AttentionItem {
  return {
    attentionId: "at_1",
    kind: "approval",
    sourceType: "approval",
    sourceId: "ap_1",
    payload,
    status: "pending",
    turnId: "tu_1",
    ticketId: null,
    expiresAt: 0,
    createdAt: 0,
  };
}

describe("ApprovalCard", () => {
  it("shows the tool and answers approve/deny", async () => {
    const onAnswer = vi.fn();
    render(
      <ApprovalCard
        attention={attentionFixture({
          actions: [{ tool: "fs.write", args_preview: '{"path":"a.txt"}', risk: "high" }],
        })}
        busy={false}
        onAnswer={onAnswer}
      />,
    );
    expect(screen.getByText("fs.write")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "仅本次允许" }));
    expect(onAnswer).toHaveBeenCalledWith("at_1", "approve");
    expect(screen.queryByRole("button", { name: "本会话允许" })).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "拒绝" }));
    expect(onAnswer).toHaveBeenCalledWith("at_1", "deny");
  });

  it("offers session approval only below high risk", async () => {
    const onAnswer = vi.fn();
    render(
      <ApprovalCard
        attention={attentionFixture({
          actions: [{ tool: "demo.read", args_preview: "{}", risk: "low" }],
        })}
        busy={false}
        onAnswer={onAnswer}
      />,
    );
    await userEvent.click(screen.getByRole("button", { name: "本会话允许" }));
    expect(onAnswer).toHaveBeenCalledWith("at_1", "approve_session");
  });

  it("shows a readable MCP label while keeping the machine key visible", () => {
    render(
      <ApprovalCard
        attention={attentionFixture({
          actions: [{
            tool: "mcp.ci_1.fake.weather",
            tool_label: "weather · Fake MCP",
            source: "mcp",
            args_preview: '{"city":"Hangzhou"}',
          }],
        })}
        busy={false}
        onAnswer={vi.fn()}
      />,
    );
    expect(screen.getByTestId("approval-tool-label").textContent)
      .toContain("weather · Fake MCP");
    expect(screen.getByText("mcp.ci_1.fake.weather")).toBeInTheDocument();
    expect(screen.getByText("MCP 外部工具")).toBeInTheDocument();
  });

  it("expands the arguments preview", async () => {
    render(
      <ApprovalCard
        attention={attentionFixture({
          actions: [{ tool: "fs.write", args_preview: '{"path":"a.txt","content":"x"}' }],
        })}
        busy={false}
        onAnswer={vi.fn()}
      />,
    );
    expect(screen.queryByText(/"path":"a.txt"/)).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "查看参数" }));
    expect(screen.getByText(/"path":"a.txt"/)).toBeInTheDocument();
  });

  it("busy disables both answers", () => {
    render(
      <ApprovalCard
        attention={attentionFixture({ actions: [{ tool: "fs.write", risk: "low" }] })}
        busy
        onAnswer={vi.fn()}
      />,
    );
    expect(screen.getByRole("button", { name: "仅本次允许" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "本会话允许" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "拒绝" })).toBeDisabled();
  });
});
