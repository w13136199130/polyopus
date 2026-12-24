import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import type { Thread } from "@/lib/api/wire";
import { SessionMenu } from "./SessionMenu";

function thread(overrides: Partial<Thread> = {}): Thread {
  return {
    threadId: "th_1",
    title: "升级测试",
    status: "active",
    lastMessageAt: 1_700_000_000,
    unreadCount: 0,
    createdAt: 1_700_000_000,
    agentId: "ag_1",
    agentVersionId: "v1",
    ...overrides,
  };
}

function renderMenu(onUpgrade = vi.fn(), target = thread()) {
  return render(
    <SessionMenu
      thread={target}
      onRename={vi.fn()}
      onPin={vi.fn()}
      onBranch={vi.fn()}
      onDelete={vi.fn()}
      onUpgrade={onUpgrade}
    />,
  );
}

describe("SessionMenu D-12 upgrade action", () => {
  it("shows upgrade for an expert thread and runs the callback", () => {
    const onUpgrade = vi.fn();
    renderMenu(onUpgrade);
    fireEvent.click(screen.getByTestId("thread-menu"));
    const item = screen.getByTestId("thread-menu-upgrade");
    expect(item).toHaveTextContent("升级到最新版本");
    fireEvent.click(item);
    expect(onUpgrade).toHaveBeenCalledWith(expect.objectContaining({
      threadId: "th_1",
      agentId: "ag_1",
    }));
  });

  it("hides upgrade when the thread has no expert or handler", () => {
    renderMenu(undefined as never, thread({ agentId: null }));
    fireEvent.click(screen.getByTestId("thread-menu"));
    expect(screen.queryByTestId("thread-menu-upgrade")).not.toBeInTheDocument();
  });
});
