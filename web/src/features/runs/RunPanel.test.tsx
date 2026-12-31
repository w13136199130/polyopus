import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { RunPanel } from "./RunPanel";
import type { AgentRunDto } from "./api";

const mocks = vi.hoisted(() => ({
  retryStep: vi.fn().mockResolvedValue({}),
  stopTurn: vi.fn().mockResolvedValue({}),
  run: {
    runId: "run_1", kind: "main", parentRunId: null, source: "chat",
    state: "running", sourceState: "running", threadId: "th_1",
    turnId: "tu_1", teamId: null, taskId: null, planId: null,
    model: "m1", usage: { inputTokens: 3, outputTokens: 2 }, result: null,
    error: null, artifacts: [], startedAt: 100, endedAt: null,
    updatedAt: 101, task: "调查",
  } as AgentRunDto,
  subagent: {
    runId: "run_sub", kind: "subagent", parentRunId: "run_1",
    source: "delegation", state: "completed", sourceState: "completed",
    threadId: "th_1", turnId: "tu_1", teamId: null, taskId: null,
    planId: null, model: "m2", usage: {}, result: null, error: null,
    artifacts: [], startedAt: 90, endedAt: 100, updatedAt: 100,
    task: "调研 A", agentName: "子智能体 A",
  } as AgentRunDto,
}));

vi.mock("@/lib/api/endpoints", () => ({
  agentRuns: {
    list: vi.fn(async () => ({
      items: [mocks.run, mocks.subagent], nextCursor: null,
    })),
    get: vi.fn(),
  },
  runs: {
    steps: vi.fn(async () => ({
      items: [{
        id: "st_1", idx: 1, status: "failed", toolKey: "fs.read",
        error: { code: "BOOM", message: "炸了" }, retryable: true,
      }],
    })),
    retryStep: mocks.retryStep,
  },
  threads: {
    messages: vi.fn(async () => ({ items: [] })), stopTurn: mocks.stopTurn,
  },
  teams: { stop: vi.fn() },
}));

describe("RunPanel execution sidebar", () => {
  beforeEach(() => {
    mocks.retryStep.mockClear();
    mocks.stopTurn.mockClear();
    mocks.run.state = "running";
    mocks.run.sourceState = "running";
    mocks.run.endedAt = null;
  });

  it("groups subagents and background runs with completion marks and inline details", async () => {
    const onClose = vi.fn();
    const client = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    });
    render(
      <QueryClientProvider client={client}>
        <RunPanel
          threadId="th_1"
          onClose={onClose}
          agentName="测试助手"
          threadTitle="执行面板会话"
        />
      </QueryClientProvider>,
    );
    await waitFor(() => expect(screen.getByTestId("run-panel")).toBeInTheDocument());
    expect(screen.getByTestId("run-panel")).toHaveTextContent("环境");
    expect(screen.getByTestId("run-panel")).toHaveTextContent("测试助手");
    expect(screen.getByTestId("run-panel")).toHaveTextContent("执行面板会话");
    await waitFor(() => expect(screen.getByTestId("run-row-run_sub")).toBeInTheDocument());
    const subagents = screen.getByTestId("run-section-subagents");
    const background = screen.getByTestId("run-section-background");
    expect(subagents).toHaveTextContent("子智能体");
    expect(subagents).toHaveTextContent("1");
    expect(background).toHaveTextContent("后台任务");
    const subagentRow = screen.getByTestId("run-row-run_sub");
    expect(subagentRow).toHaveTextContent("✓");
    expect(subagentRow).toHaveAttribute("aria-label", "调研 A · 已完成");
    const mainRow = screen.getByTestId("run-row-run_1");
    expect(mainRow).toHaveAttribute("data-run-state", "running");
    expect(screen.queryByTestId("run-detail")).toBeNull();
    await userEvent.click(mainRow);
    await waitFor(() => expect(screen.getByTestId("run-step-st_1")).toHaveAttribute(
      "data-step-status", "failed",
    ));
    expect(screen.getByTestId("run-step-st_1")).toHaveTextContent("BOOM: 炸了");
    await userEvent.click(screen.getByTestId("run-retry-st_1"));
    await waitFor(() => expect(mocks.retryStep).toHaveBeenCalledWith("run_1", "st_1"));
    await userEvent.click(screen.getByTestId("run-cancel"));
    await waitFor(() => expect(mocks.stopTurn).toHaveBeenCalledWith("th_1", "tu_1"));

    await userEvent.click(screen.getByRole("button", { name: /后台任务/ }));
    expect(screen.queryByTestId("run-row-run_1")).toBeNull();
    expect(screen.getByTestId("run-row-run_sub")).toBeInTheDocument();
    await userEvent.click(screen.getByTestId("activity-hide"));
    expect(onClose).toHaveBeenCalledTimes(1);
  });
});
