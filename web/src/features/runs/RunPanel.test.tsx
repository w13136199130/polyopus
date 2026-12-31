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
}));

vi.mock("@/lib/api/endpoints", () => ({
  agentRuns: {
    list: vi.fn(async () => ({ items: [mocks.run], nextCursor: null })),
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

describe("RunPanel", () => {
  beforeEach(() => {
    mocks.retryStep.mockClear();
    mocks.stopTurn.mockClear();
    mocks.run.state = "running";
    mocks.run.sourceState = "running";
    mocks.run.endedAt = null;
  });

  it("shows running runs, real failed steps, retry and cancel", async () => {
    const client = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    });
    render(
      <QueryClientProvider client={client}>
        <RunPanel threadId="th_1" />
      </QueryClientProvider>,
    );
    await waitFor(() => expect(screen.getByTestId("run-panel")).toBeInTheDocument());
    expect(screen.getByTestId("run-counts")).toHaveTextContent("1 个任务进行中");
    const active = screen.getByTestId("run-active-run_1");
    expect(active).toHaveAttribute("data-run-state", "running");
    expect(screen.queryByTestId("run-row-run_1")).toBeNull();
    await userEvent.click(screen.getByTestId("run-process-run_1"));
    await waitFor(() => expect(screen.getByTestId("run-step-st_1")).toHaveAttribute(
      "data-step-status", "failed",
    ));
    expect(screen.getByTestId("run-step-st_1")).toHaveTextContent("BOOM: 炸了");
    await userEvent.click(screen.getByTestId("run-retry-st_1"));
    await waitFor(() => expect(mocks.retryStep).toHaveBeenCalledWith("run_1", "st_1"));
    await userEvent.click(screen.getByTestId("run-cancel"));
    await waitFor(() => expect(mocks.stopTurn).toHaveBeenCalledWith("th_1", "tu_1"));
  });

  it("keeps finished runs out of the chat until run history is opened", async () => {
    mocks.run.state = "completed";
    mocks.run.sourceState = "completed";
    mocks.run.endedAt = 110;
    const client = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    });
    render(
      <QueryClientProvider client={client}>
        <RunPanel threadId="th_1" />
      </QueryClientProvider>,
    );
    await waitFor(() => expect(screen.getByTestId("run-panel")).toBeInTheDocument());
    expect(screen.getByTestId("run-counts")).toHaveTextContent("当前没有正在执行的任务");
    expect(screen.queryByTestId("run-row-run_1")).toBeNull();
    await userEvent.click(screen.getByTestId("run-history-toggle"));
    expect(screen.getByTestId("run-row-run_1")).toHaveAttribute(
      "data-run-state", "completed",
    );
    expect(screen.getByTestId("run-row-run_1")).toHaveTextContent("已完成");
    expect(screen.getByTestId("run-row-run_1").textContent).not.toContain("✓");
  });
});
