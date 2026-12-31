import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { PlanCard } from "./PlanCard";
import type { PlanView } from "./api";

const executeMutate = vi.fn().mockResolvedValue({});
const reviseMutate = vi.fn().mockResolvedValue({});
const cancelMutate = vi.fn().mockResolvedValue({});

const basePlan: PlanView = {
  planId: "pl_1",
  threadId: "th_1",
  currentRevision: 1,
  revision: 1,
  status: "pending_confirmation",
  planStatus: "pending_confirmation",
  title: "发布检查计划",
  summary: "先检查发布说明。",
  budget: {},
  sourceTurnId: "tu_1",
  createdBy: "u1",
  createdAt: 1,
  updatedAt: 1,
  confirmedBy: null,
  confirmedAt: null,
  executions: [],
  revisions: [{
    revision: 1, status: "pending_confirmation", title: "发布检查计划",
    summary: "先检查发布说明。", createdAt: 1, confirmedBy: null,
    confirmedAt: null,
  }],
  tasks: [
    {
      taskId: "t1", seq: 1, description: "检查发布说明",
      deps: [], assignee: "lead", acceptance: ["引用行号"],
      budget: {}, expectedArtifacts: ["release-check.md"], priority: 1,
      status: "done", executionId: null, turnId: "tu_a", runId: "run_a",
      result: { status: "done", summary: "已完成检查" }, error: null,
      artifacts: [], usage: {}, startedAt: 1, endedAt: 2, updatedAt: 2,
    },
    {
      taskId: "t2", seq: 2, description: "整理检查结果",
      deps: ["t1"], assignee: "lead", acceptance: [], budget: {},
      expectedArtifacts: [], priority: 0, status: "needs_approval",
      executionId: null, turnId: null, runId: null, result: null,
      error: null, artifacts: [], usage: {}, startedAt: null, endedAt: null,
      updatedAt: 2,
    },
  ],
};

let currentPlan: PlanView = basePlan;

vi.mock("@/features/plans/api", () => ({
  useThreadPlans: () => ({
    data: { items: [currentPlan] }, isLoading: false,
  }),
  useExecutePlan: () => ({ isPending: false, mutateAsync: executeMutate }),
  useRevisePlan: () => ({ isPending: false, mutateAsync: reviseMutate }),
  useCancelPlan: () => ({ isPending: false, mutateAsync: cancelMutate }),
}));

describe("PlanCard", () => {
  beforeEach(() => {
    currentPlan = basePlan;
    executeMutate.mockClear();
    reviseMutate.mockClear();
    cancelMutate.mockClear();
  });

  it("renders task states and confirms execution by plan_id + revision", async () => {
    render(<PlanCard threadId="th_1" />);
    expect(screen.getByTestId("plan-card")).toHaveTextContent("发布检查计划");
    expect(screen.getByTestId("plan-progress")).toHaveTextContent("任务 1/2 已完成");
    expect(screen.getByTestId("plan-task-t1")).toHaveAttribute(
      "data-task-status", "done",
    );
    expect(screen.getByTestId("plan-task-t2")).toHaveAttribute(
      "data-task-status", "needs_approval",
    );
    expect(screen.getByTestId("plan-task-t2")).toHaveTextContent("等待审批");
    expect(screen.getByTestId("plan-task-t1")).toHaveTextContent("已完成检查");
    await userEvent.click(screen.getByTestId("plan-execute"));
    await waitFor(() => expect(executeMutate).toHaveBeenCalledWith({
      planId: "pl_1", revision: 1,
    }));
  });

  it("revises the plan as a new revision from the editor", async () => {
    render(<PlanCard threadId="th_1" />);
    await userEvent.click(screen.getByTestId("plan-revise"));
    await userEvent.click(screen.getByTestId("plan-revise-save"));
    await waitFor(() => expect(reviseMutate).toHaveBeenCalled());
    const input = reviseMutate.mock.calls[0][0];
    expect(input.planId).toBe("pl_1");
    expect(input.baseRevision).toBe(1);
    expect(input.payload.tasks[0].id).toBe("t1");
  });

  it("collapses the task list and keeps completion progress in the header", async () => {
    render(<PlanCard threadId="th_1" />);
    expect(screen.getByTestId("plan-task-t1")).toBeInTheDocument();
    await userEvent.click(screen.getByTestId("plan-collapse"));
    expect(screen.queryByTestId("plan-task-t1")).toBeNull();
    expect(screen.getByTestId("plan-progress")).toHaveTextContent("任务 1/2 已完成");
    expect(screen.getByTestId("plan-execute")).toBeInTheDocument();
    expect(screen.getByTestId("plan-collapse")).toHaveAttribute(
      "aria-expanded", "false",
    );
  });

  it("cancels the current revision and hides execute once running", async () => {
    currentPlan = {
      ...basePlan,
      status: "executing",
      planStatus: "executing",
      tasks: basePlan.tasks.map((task) => ({
        ...task, status: task.taskId === "t1" ? "running" : "pending",
      })),
    };
    render(<PlanCard threadId="th_1" />);
    expect(screen.queryByTestId("plan-execute")).toBeNull();
    expect(screen.getByTestId("plan-task-t1")).toHaveAttribute(
      "data-task-status", "running",
    );
    await userEvent.click(screen.getByTestId("plan-cancel"));
    await waitFor(() => expect(cancelMutate).toHaveBeenCalledWith({
      planId: "pl_1", revision: 1,
    }));
  });
});
