import { fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { describe, expect, it, vi } from "vitest";

import type { Thread } from "@/lib/api/wire";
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
