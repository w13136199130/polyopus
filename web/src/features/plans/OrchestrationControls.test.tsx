import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { OrchestrationControls } from "./OrchestrationControls";

const mocks = vi.hoisted(() => ({
  decisions: vi.fn(async (): Promise<{
    items: unknown[];
    nextCursor: string | null;
  }> => ({ items: [], nextCursor: null })),
  confirm: vi.fn(async () => ({})),
  dismiss: vi.fn(async () => ({})),
}));

vi.mock("@/lib/api/endpoints", () => ({
  orchestration: {
    decisions: mocks.decisions,
    confirm: mocks.confirm,
    dismiss: mocks.dismiss,
  },
}));

function withClient(node: ReactNode) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  return <QueryClientProvider client={client}>{node}</QueryClientProvider>;
}

describe("OrchestrationControls", () => {
  beforeEach(() => {
    mocks.decisions.mockReset();
    mocks.decisions.mockResolvedValue({ items: [], nextCursor: null });
    mocks.confirm.mockClear();
    mocks.dismiss.mockClear();
  });

  it("renders nothing for the default automatic flow", () => {
    const { rerender } = render(withClient(
      <OrchestrationControls mode="act" settings={{}} />,
    ));
    expect(screen.queryByTestId("orchestration-controls")).toBeNull();
    expect(screen.queryByTestId("orchestration-mode")).toBeNull();
    expect(mocks.decisions).not.toHaveBeenCalled();

    rerender(withClient(
      <OrchestrationControls
        mode="act"
        settings={{ orchestrationMode: "auto" }}
        threadId="th_1"
      />,
    ));
    expect(screen.queryByTestId("orchestration-controls")).toBeNull();
    expect(screen.queryByTestId("orchestration-max-tasks")).toBeNull();
  });

  it("does not prompt for legacy ask decisions outside Act", () => {
    render(withClient(
      <OrchestrationControls
        mode="plan"
        threadId="th_1"
        settings={{ orchestrationMode: "ask" }}
      />,
    ));
    expect(screen.queryByTestId("orchestration-controls")).toBeNull();
    expect(mocks.decisions).not.toHaveBeenCalled();
  });

  it("asks for confirmation for a legacy Ask-mode proposal", async () => {
    mocks.decisions.mockResolvedValue({
      items: [{
        decisionId: "od_pending", threadId: "th_1", turnId: "tu_1",
        runId: "run_1", mode: "ask", decision: "needs_confirmation",
        reason: "approval_required", candidates: [{ subagentId: "sg_1" }],
        kept: [{ subagentId: "sg_1" }], dropped: [], planId: null,
        executionId: null, budget: {}, detail: {
          previewTasks: [{ id: "t1" }, { id: "t2" }],
        }, createdAt: 1,
      }],
      nextCursor: null,
    });
    render(withClient(
      <OrchestrationControls
        mode="act"
        threadId="th_1"
        settings={{ orchestrationMode: "ask" }}
      />,
    ));
    const prompt = await screen.findByTestId("orchestration-confirm");
    expect(prompt).toHaveTextContent("2 个并行任务");
    await userEvent.click(screen.getByTestId("orchestration-confirm-yes"));
    await waitFor(() => expect(mocks.confirm).toHaveBeenCalledWith(
      "th_1", "od_pending",
    ));
    await userEvent.click(screen.getByTestId("orchestration-confirm-no"));
    await waitFor(() => expect(mocks.dismiss).toHaveBeenCalledWith(
      "th_1", "od_pending",
    ));
  });
});
