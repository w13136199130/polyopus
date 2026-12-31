import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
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

  it("switches mode and edits the max task budget in Act", async () => {
    const onChange = vi.fn();
    render(withClient(
      <OrchestrationControls
        mode="act"
        settings={{ orchestrationMode: "auto", orchestrationBudget: { maxTasks: 2 } }}
        onChange={onChange}
      />,
    ));
    expect(screen.getByTestId("orchestration-mode")).toHaveValue("auto");
    expect(screen.getByTestId("orchestration-max-tasks")).toHaveValue(2);
    const input = screen.getByTestId("orchestration-max-tasks");
    fireEvent.change(input, { target: { value: "5" } });
    expect(onChange).toHaveBeenCalledWith({
      orchestrationBudget: { maxTasks: 5 },
    });
    await userEvent.selectOptions(screen.getByTestId("orchestration-mode"), "off");
    expect(onChange).toHaveBeenCalledWith({ orchestrationMode: "off" });
  });

  it("defaults to off and hides the budget field", () => {
    render(withClient(
      <OrchestrationControls mode="act" settings={{}} onChange={vi.fn()} />,
    ));
    expect(screen.getByTestId("orchestration-mode")).toHaveValue("off");
    expect(screen.queryByTestId("orchestration-max-tasks")).toBeNull();
  });

  it("disables auto-dispatch in Ask and Plan and explains the mode boundary", () => {
    const { rerender } = render(withClient(
      <OrchestrationControls
        mode="ask"
        settings={{ orchestrationMode: "auto" }}
        onChange={vi.fn()}
      />,
    ));
    expect(screen.getByTestId("orchestration-mode")).toBeDisabled();
    expect(screen.getByTestId("orchestration-mode-hint"))
      .toHaveTextContent("Ask / Plan");
    rerender(withClient(
      <OrchestrationControls
        mode="plan"
        settings={{ orchestrationMode: "auto" }}
        onChange={vi.fn()}
      />,
    ));
    expect(screen.getByTestId("orchestration-mode")).toBeDisabled();
  });

  it("asks for confirmation in Ask mode and can confirm or dismiss", async () => {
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
        onChange={vi.fn()}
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
