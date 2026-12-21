import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router";
import { describe, expect, it, vi } from "vitest";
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
  mode: "parallel_fanout",
  planner: "none",
  summaryMode: "deterministic",
  negotiation: false,
};

vi.mock("@/features/teams/api", () => ({
  useTeams: () => ({
    data: { items: [team] },
    isLoading: false,
    isError: false,
    isFetching: false,
    refetch: vi.fn(),
  }),
  useCreateTeam: () => ({ isPending: false, mutateAsync: vi.fn() }),
  useRunTeam: () => ({ isPending: false, mutateAsync: vi.fn() }),
  useStopTeam: () => ({ isPending: false, mutate: vi.fn() }),
}));

vi.mock("@/lib/auth/permissions", () => ({ useCan: () => true }));

describe("TeamPanel", () => {
  it("labels the lead as display-only and discloses parallel fan-out", async () => {
    const { container } = render(
      <ToastProvider>
        <MemoryRouter>
          <TeamPanel agents={[]} />
        </MemoryRouter>
      </ToastProvider>,
    );
    expect(screen.getByTestId("team-execution-note"))
      .toHaveTextContent("尚未接入规划型协调者");
    expect(screen.getByTestId("team-row")).toHaveTextContent("负责人");
    expect(screen.getByTestId("team-row")).not.toHaveTextContent("协调者");
    expect(container.textContent).not.toContain("协调者会按成员拆分任务");

    await userEvent.click(screen.getByTestId("team-run"));
    expect(screen.getByTestId("team-parallel-note"))
      .toHaveTextContent("同一任务会原样发送");
    expect(screen.getByTestId("team-parallel-note"))
      .toHaveTextContent("没有协调者自动拆解或协商");
  });
});
