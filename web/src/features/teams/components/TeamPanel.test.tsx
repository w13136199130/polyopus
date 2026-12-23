import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ToastProvider } from "@/components/ui";
import type { TeamRow } from "@/lib/api/wire";
import { TeamPanel } from "./TeamPanel";

const team: TeamRow = {
  id: "tm_1",
  teamId: "tm_1",
  name: "发布保障组",
  description: "发布检查",
  memberCount: 2,
  members: [
    { agentId: "ag_lead", name: "负责人专家", role: "lead", status: "published", version: 1 },
    { agentId: "ag_member", name: "执行专家", role: "member", status: "published", version: 1 },
  ],
  createdBy: "u1",
  createdAt: 1,
  updatedAt: 1,
  version: 1,
  mode: "supervisor",
  planner: "lead",
  summaryMode: "deterministic",
  negotiation: false,
  latestRun: {
    id: "rn_1",
    runId: "rn_1",
    teamId: "tm_1",
    roomThreadId: "th_room",
    task: "核对发布说明",
    mode: "supervisor",
    planner: "fallback",
    state: "running",
    plan: {
      tasks: [
        { id: "t1", memberAgentId: "ag_member", task: "检查变更", dependsOn: [], priority: 2 },
        { id: "t2", memberAgentId: "ag_member", task: "汇总风险", dependsOn: ["t1"], priority: 1 },
      ],
    },
    budget: { maxTasks: 8, maxTotalSeconds: 3600 },
    usage: {},
    fallbackReason: "planner_timeout",
    createdBy: "u1",
    createdAt: 10,
    updatedAt: 11,
    endedAt: null,
  },
  latestDelegations: [
    {
      id: "dg_1",
      delegationId: "dg_1",
      teamId: "tm_1",
      parentRunId: "rn_1",
      memberAgentId: "ag_member",
      speaker: "执行专家",
      childThreadId: "th_child",
      state: "ended",
      taskId: "t1",
      task: "检查变更",
      dependsOn: [],
      priority: 2,
      summary: "变更检查完成",
      result: {
        status: "completed",
        summary: "变更检查完成",
        artifacts: [{ artifactId: "ar_abc", kind: "report", ref: "tool_outputs/a.txt" }],
      },
      attempts: 1,
    },
    {
      id: "dg_2",
      delegationId: "dg_2",
      teamId: "tm_1",
      parentRunId: "rn_1",
      memberAgentId: "ag_member",
      speaker: "执行专家",
      childThreadId: "th_child2",
      state: "running",
      taskId: "t2",
      task: "汇总风险",
      dependsOn: ["t1"],
      priority: 1,
      attempts: 1,
    },
  ],
};

const runMutate = vi.hoisted(() => vi.fn(async (..._args: unknown[]) => ({
  runId: "rn_2",
  parentRunId: "rn_2",
  roomThreadId: "th_room_2",
  task: "检查发布说明",
  mode: "supervisor" as const,
  planner: "lead" as const,
  summaryMode: "deterministic",
  negotiation: false,
  plan: { tasks: [] },
  budget: {},
  usage: {},
  fallbackReason: "",
  delegations: [],
})));

vi.mock("@/features/teams/api", () => ({
  useTeams: () => ({
    data: { items: [team] },
    isLoading: false,
    isError: false,
    isFetching: false,
    refetch: vi.fn(),
  }),
  useCreateTeam: () => ({ isPending: false, mutateAsync: vi.fn() }),
  useRunTeam: () => ({ isPending: false, mutateAsync: runMutate }),
  useStopTeam: () => ({ isPending: false, mutate: vi.fn() }),
}));

vi.mock("@/lib/auth/permissions", () => ({ useCan: () => true }));

describe("TeamPanel", () => {
  beforeEach(() => {
    runMutate.mockClear();
  });

  it("shows supervisor mode, planner fallback, task DAG and member results", () => {
    render(
      <ToastProvider>
        <MemoryRouter>
          <TeamPanel agents={[]} />
        </MemoryRouter>
      </ToastProvider>,
    );
    expect(screen.getByTestId("team-execution-note"))
      .toHaveTextContent("监督者模式");
    expect(screen.getByTestId("team-row")).toHaveTextContent("负责人");
    const meta = screen.getByTestId("team-latest-run-meta");
    expect(meta).toHaveTextContent("监督者");
    expect(meta).toHaveTextContent("降级兜底");
    expect(screen.getByTestId("team-fallback-reason")).toHaveTextContent("planner_timeout");
    const tasks = screen.getAllByTestId("team-task");
    expect(tasks).toHaveLength(2);
    expect(tasks[0]).toHaveTextContent("检查变更");
    expect(tasks[0]).toHaveTextContent("完成");
    expect(tasks[0]).toHaveTextContent("ar_abc");
    expect(tasks[1]).toHaveTextContent("依赖 t1");
    expect(tasks[1]).toHaveTextContent("运行中");
  });

  it("can launch a supervisor run with a budget", async () => {
    render(
      <ToastProvider>
        <MemoryRouter>
          <TeamPanel agents={[]} />
        </MemoryRouter>
      </ToastProvider>,
    );
    await userEvent.click(screen.getByTestId("team-run"));
    expect(screen.getByTestId("team-run-mode")).toHaveValue("supervisor");
    expect(screen.getByTestId("team-run-note")).toHaveTextContent("监督者模式");
    await userEvent.selectOptions(screen.getByTestId("team-run-mode"), "parallel_fanout");
    expect(screen.getByTestId("team-run-note")).toHaveTextContent("同一任务会原样发送");
    await userEvent.selectOptions(screen.getByTestId("team-run-mode"), "supervisor");
    await userEvent.type(screen.getByTestId("team-run-task"), "检查发布说明");
    await userEvent.clear(screen.getByTestId("team-budget-max-tasks"));
    await userEvent.type(screen.getByTestId("team-budget-max-tasks"), "6");
    await userEvent.clear(screen.getByTestId("team-budget-max-seconds"));
    await userEvent.type(screen.getByTestId("team-budget-max-seconds"), "120");
    await userEvent.click(screen.getByTestId("team-run-submit"));
    await waitFor(() => expect(runMutate).toHaveBeenCalledTimes(1));
    expect(runMutate.mock.calls[0]?.[0]).toMatchObject({
      teamId: "tm_1",
      task: "检查发布说明",
      mode: "supervisor",
      memberIds: ["ag_member"],
      budget: { maxTasks: 6, maxTotalSeconds: 120 },
    });
    // New state: the drawer closes after a real submit (not stale copy only).
    await waitFor(() => {
      expect(screen.queryByTestId("team-run-task")).not.toBeInTheDocument();
    });
  });
});
