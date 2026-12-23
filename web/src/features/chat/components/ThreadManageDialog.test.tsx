import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import type { AgentRow, Thread } from "@/lib/api/wire";
import { ThreadManageDialog } from "./ThreadManageDialog";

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

function thread(
  threadId: string, title: string, status = "active", agentId: string | null = null,
): Thread {
  return {
    threadId,
    title,
    status,
    preview: `预览 ${title}`,
    lastMessageAt: 1_700_000_000,
    unreadCount: 0,
    createdAt: 1_700_000_000,
    agentId,
  };
}

function renderDialog(onAction = vi.fn(async () => undefined)) {
  render(
    <ThreadManageDialog
      open
      onOpenChange={vi.fn()}
      threads={[
        thread("t1", "会话一", "active", "ag_1"),
        thread("t2", "会话二", "archived", "ag_1"),
        thread("t3", "会话三", "active"),
      ]}
      agents={[agent("ag_1", "专家甲")]}
      onAction={onAction}
    />,
  );
  return onAction;
}

describe("ThreadManageDialog", () => {
  it("selects across the scrollable list and archives active rows", async () => {
    const onAction = renderDialog();
    expect(screen.getAllByTestId("thread-manage-row")).toHaveLength(3);

    fireEvent.click(screen.getByLabelText("选择会话 会话一"));
    fireEvent.click(screen.getByLabelText("选择会话 会话二"));
    expect(screen.getByTestId("thread-bulk-count")).toHaveTextContent("已选 2 / 共 3 条");

    fireEvent.click(screen.getByTestId("thread-bulk-archive"));
    await waitFor(() => expect(onAction).toHaveBeenCalledTimes(1));
    const [action, targets] = onAction.mock.calls[0] as unknown as [
      string, Thread[],
    ];
    expect(action).toBe("archive");
    expect(targets.map((item) => item.threadId)).toEqual(["t1"]);
  });

  it("supports select-all, restore of archived rows and confirmed delete", async () => {
    const onAction = renderDialog();
    fireEvent.click(screen.getByTestId("thread-bulk-select-all"));
    expect(screen.getByTestId("thread-bulk-count")).toHaveTextContent("已选 3 / 共 3 条");

    fireEvent.click(screen.getByTestId("thread-bulk-unarchive"));
    await waitFor(() => expect(onAction).toHaveBeenCalledTimes(1));
    expect((onAction.mock.calls[0] as unknown as [string, Thread[]])[0]).toBe("unarchive");
    expect(
      (onAction.mock.calls[0] as unknown as [string, Thread[]])[1]
        .map((item) => item.threadId),
    ).toEqual(["t2"]);

    // Selection clears after a successful action; select all again and delete.
    fireEvent.click(screen.getByTestId("thread-bulk-select-all"));
    fireEvent.click(screen.getByTestId("thread-bulk-delete"));
    expect(screen.getByTestId("thread-bulk-confirm")).toBeInTheDocument();
    fireEvent.click(screen.getByTestId("thread-bulk-confirm-delete"));
    await waitFor(() => expect(onAction).toHaveBeenCalledTimes(2));
    const [action, targets] = onAction.mock.calls[1] as unknown as [
      string, Thread[],
    ];
    expect(action).toBe("delete");
    expect(targets).toHaveLength(3);
    expect((onAction.mock.calls[1] as unknown as [
      string, Thread[], { compact?: boolean } | undefined,
    ])[2]).toEqual({ compact: false });
  });

  it("offers delete-and-compact from the bulk confirmation", async () => {
    const onAction = renderDialog();
    fireEvent.click(screen.getByLabelText("选择会话 会话三"));
    fireEvent.click(screen.getByTestId("thread-bulk-delete"));
    fireEvent.click(screen.getByTestId("thread-bulk-confirm-compact"));
    await waitFor(() => expect(onAction).toHaveBeenCalledTimes(1));
    const [action, targets, options] = onAction.mock.calls[0] as unknown as [
      string, Thread[], { compact?: boolean } | undefined,
    ];
    expect(action).toBe("delete");
    expect(targets.map((item) => item.threadId)).toEqual(["t3"]);
    expect(options).toEqual({ compact: true });
  });
});
