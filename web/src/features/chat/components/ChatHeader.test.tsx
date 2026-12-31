import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import type { Thread } from "@/lib/api/wire";
import { ChatHeader } from "./ChatHeader";

vi.mock("./SessionMenu", () => ({ SessionMenu: () => null }));
vi.mock("@/features/capabilities/CapabilitySummary", () => ({
  CapabilitySummary: () => null,
}));
vi.mock("@/features/notifications/NotificationBell", () => ({
  NotificationBell: () => null,
}));

const thread: Thread = {
  threadId: "th_1",
  title: "会话测试",
  status: "active",
  lastMessageAt: null,
  unreadCount: 0,
  createdAt: 1,
};

function props(overrides: Partial<Parameters<typeof ChatHeader>[0]> = {}) {
  return {
    thread,
    agent: undefined,
    modelLabel: "FakeModel",
    activityOpen: false,
    activityAvailable: true,
    onToggleActivity: vi.fn(),
    dockOpen: false,
    onToggleDock: vi.fn(),
    railOpen: true,
    onToggleRail: vi.fn(),
    onShare: vi.fn(),
    onRename: vi.fn(),
    onPin: vi.fn(),
    onBranch: vi.fn(),
    onDelete: vi.fn(),
    onOpenSessions: vi.fn(),
    ...overrides,
  };
}

describe("ChatHeader", () => {
  it("keeps context usage out of the top bar", () => {
    render(<ChatHeader {...props()} />);
    expect(screen.queryByTestId("chat-context-open")).toBeNull();
  });

  it("opens the execution sidebar and hides the control when unavailable", async () => {
    const onToggleActivity = vi.fn();
    const { rerender } = render(
      <ChatHeader
        {...props({ activityAvailable: true, onToggleActivity })}
      />,
    );
    const button = screen.getByTestId("activity-toggle");
    expect(button).toHaveAttribute("aria-pressed", "false");
    expect(button).toHaveAttribute("aria-label", "显示会话面板");
    await userEvent.click(button);
    expect(onToggleActivity).toHaveBeenCalledTimes(1);
    rerender(<ChatHeader {...props({
      activityOpen: true, activityAvailable: true,
    })} />);
    expect(screen.getByTestId("activity-toggle")).toHaveAttribute(
      "aria-label", "隐藏会话面板",
    );
    rerender(<ChatHeader {...props({ activityAvailable: false })} />);
    expect(screen.queryByTestId("activity-toggle")).toBeNull();
  });
});
