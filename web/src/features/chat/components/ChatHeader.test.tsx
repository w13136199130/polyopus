import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import type { Thread } from "@/lib/api/wire";
import { contextHot, contextPercent } from "@/features/chat/context-usage";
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
  title: "上下文测试",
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
    onOpenContext: vi.fn(),
    ...overrides,
  };
}

describe("context usage helpers", () => {
  it("clamps percentages and flags the hot threshold", () => {
    expect(contextPercent(null)).toBe(0);
    expect(contextPercent({ used: 0, window: 0 })).toBe(0);
    expect(contextPercent({ used: 3500, window: 10000 })).toBe(35);
    expect(contextPercent({ used: 12000, window: 10000 })).toBe(100);
    expect(contextHot(84)).toBe(false);
    expect(contextHot(85)).toBe(true);
  });
});

describe("ChatHeader context ring (G-CHAT-03)", () => {
  it("shows percentage, token title and opens the budget dialog", async () => {
    const onOpenContext = vi.fn();
    render(
      <ChatHeader
        {...props({ onOpenContext, contextUsage: { used: 3500, window: 10000 } })}
      />,
    );
    const button = screen.getByTestId("chat-context-open");
    expect(button).toHaveAttribute("data-context-percent", "35");
    expect(button).toHaveAttribute("aria-label", "上下文用量 35%");
    expect(button).toHaveAttribute(
      "title", "上下文用量 35%：3,500 / 10,000 tokens",
    );
    expect(button).toHaveTextContent("上下文 35%");
    await userEvent.click(button);
    expect(onOpenContext).toHaveBeenCalledTimes(1);
  });

  it("stays honest while usage is not loaded yet", () => {
    render(<ChatHeader {...props({ contextUsage: null })} />);
    const button = screen.getByTestId("chat-context-open");
    expect(button).toHaveAttribute("data-context-percent", "0");
    expect(button).toHaveAttribute("aria-label", "查看上下文预算与压缩");
    expect(button).toHaveTextContent("上下文");
  });

  it("marks an estimated usage value instead of presenting it as actual", () => {
    render(
      <ChatHeader
        {...props({
          contextUsage: { used: 3500, window: 10000, estimated: true },
        })}
      />,
    );
    const button = screen.getByTestId("chat-context-open");
    expect(button).toHaveAttribute(
      "title", "估算上下文用量 35%：3,500 / 10,000 tokens",
    );
    expect(button).toHaveAttribute("aria-label", "估算上下文用量 35%");
    expect(button).toHaveTextContent("估算 35%");
  });
});

describe("ChatHeader activity rail toggle", () => {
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
