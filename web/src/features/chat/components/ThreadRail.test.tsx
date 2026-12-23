import { fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { describe, expect, it, vi } from "vitest";

import type { AgentRow, Thread } from "@/lib/api/wire";
import { ThreadRail } from "./ThreadRail";

function threads(count: number): Thread[] {
  return Array.from({ length: count }, (_, index) => ({
    threadId: `th_${index}`,
    title: `会话 ${index}`,
    status: "active",
    lastMessageAt: 1_700_000_000 - index,
    unreadCount: 0,
    createdAt: 1_700_000_000 - index,
    agentId: null,
  }));
}

function renderRail(activeId: string) {
  return render(
    <MemoryRouter>
      <ThreadRail
        threads={threads(12)}
        loading={false}
        activeId={activeId}
        error={false}
        agents={[]}
        selectedAgentId=""
        onSelect={vi.fn()}
        onCreate={vi.fn()}
        onSelectAgent={vi.fn()}
        onRetry={vi.fn()}
        onRename={vi.fn()}
        onPin={vi.fn()}
        onBranch={vi.fn()}
        onDelete={vi.fn()}
      />
    </MemoryRouter>,
  );
}

function agent(agentId: string, name: string): AgentRow {
  return {
    agentId,
    id: agentId,
    name,
    description: "专家描述",
    status: "published",
    createdAt: 1,
    updatedAt: 1,
    version: 1,
    systemPrompt: "",
    model: "deepseek-flash",
  };
}

function expertThread(
  threadId: string, title: string, agentId: string | null, unreadCount = 0,
): Thread {
  return {
    threadId,
    title,
    status: "active",
    lastMessageAt: 1_700_000_000,
    unreadCount,
    createdAt: 1_700_000_000,
    agentId,
  };
}

describe("ThreadRail expert accordion and unread badge", () => {
  it("clicking an expert collapses the other experts' conversations", () => {
    const onSelectAgent = vi.fn();
    render(
      <MemoryRouter>
        <ThreadRail
          threads={[
            expertThread("a1", "A 会话 1", "ag_a", 1),
            expertThread("a2", "A 会话 2", "ag_a", 2),
            expertThread("b1", "B 会话 1", "ag_b"),
            expertThread("d1", "默认会话", null),
          ]}
          loading={false}
          activeId="a1"
          error={false}
          agents={[agent("ag_a", "专家A"), agent("ag_b", "专家B")]}
          selectedAgentId=""
          onSelect={vi.fn()}
          onCreate={vi.fn()}
          onSelectAgent={onSelectAgent}
          onRetry={vi.fn()}
          onRename={vi.fn()}
          onPin={vi.fn()}
          onBranch={vi.fn()}
          onDelete={vi.fn()}
        />
      </MemoryRouter>,
    );

    expect(screen.getAllByTestId("thread-row")).toHaveLength(4);
    // The active conversation owns no unread badge; other rows still do.
    expect(screen.getAllByTestId("thread-unread")).toHaveLength(1);
    expect(screen.getByTestId("thread-unread")).toHaveTextContent("2");

    fireEvent.click(screen.getByText("专家A").closest("button")!);
    expect(onSelectAgent).toHaveBeenCalledWith("ag_a");
    expect(screen.getAllByTestId("thread-row")).toHaveLength(2);
    expect(screen.getByText("A 会话 1")).toBeInTheDocument();
    expect(screen.getByText("A 会话 2")).toBeInTheDocument();
    expect(screen.queryByText("B 会话 1")).not.toBeInTheDocument();
    expect(screen.queryByText("默认会话")).not.toBeInTheDocument();

    fireEvent.click(screen.getByText("专家B").closest("button")!);
    expect(onSelectAgent).toHaveBeenLastCalledWith("ag_b");
    expect(screen.getAllByTestId("thread-row")).toHaveLength(1);
    expect(screen.getByText("B 会话 1")).toBeInTheDocument();
    expect(screen.queryByText("A 会话 1")).not.toBeInTheDocument();
  });
});

describe("ThreadRail archived filter and manager entry", () => {
  it("hides archived threads and opens the manager from the header button", () => {
    const onManage = vi.fn();
    render(
      <MemoryRouter>
        <ThreadRail
          threads={[
            expertThread("active-1", "还在的会话", null),
            { ...expertThread("archived-1", "已归档会话", null), status: "archived" },
          ]}
          loading={false}
          activeId="active-1"
          error={false}
          agents={[]}
          selectedAgentId=""
          onSelect={vi.fn()}
          onCreate={vi.fn()}
          onSelectAgent={vi.fn()}
          onManage={onManage}
          onRetry={vi.fn()}
          onRename={vi.fn()}
          onPin={vi.fn()}
          onBranch={vi.fn()}
          onDelete={vi.fn()}
        />
      </MemoryRouter>,
    );
    expect(screen.getByText("还在的会话")).toBeInTheDocument();
    expect(screen.queryByText("已归档会话")).not.toBeInTheDocument();
    fireEvent.click(screen.getByTestId("rail-manage-threads"));
    expect(onManage).toHaveBeenCalledTimes(1);
  });
});

describe("ThreadRail overflow toggle", () => {
  it("keeps 展开更多/收起 available when the active thread is beyond the first page", () => {
    renderRail("th_11");

    expect(screen.getAllByTestId("thread-row")).toHaveLength(8);
    const expand = screen.getByTestId("expert-more");
    expect(expand).toHaveTextContent("展开更多");

    fireEvent.click(expand);
    expect(screen.getAllByTestId("thread-row")).toHaveLength(12);
    const collapse = screen.getByTestId("expert-collapse");
    expect(collapse).toHaveTextContent("收起");

    fireEvent.click(collapse);
    expect(screen.getAllByTestId("thread-row")).toHaveLength(8);
    expect(screen.getByTestId("expert-more")).toBeInTheDocument();
  });
});
