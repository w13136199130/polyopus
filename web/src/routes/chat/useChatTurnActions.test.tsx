import { act, renderHook } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { Message } from "@/lib/api/wire";
import { ChatStreamStore } from "@/features/chat/streamStore";
import { useChatTurnActions } from "./useChatTurnActions";

const editMutate = vi.fn();

vi.mock("@/components/ui", () => ({
  useToast: () => ({
    error: vi.fn(), success: vi.fn(), warning: vi.fn(), info: vi.fn(),
  }),
}));

vi.mock("@/features/chat/api", () => ({
  useBranchMessage: () => ({ mutate: vi.fn() }),
  useEditTurn: () => ({ mutate: editMutate }),
  useRegenerateTurn: () => ({ mutate: vi.fn() }),
  useRetryStep: () => ({ mutateAsync: vi.fn() }),
  useStopTurn: () => ({ mutate: vi.fn() }),
}));

function assistant(status: "streaming" | "completed"): Message {
  return {
    messageId: "msg_a",
    threadId: "t1",
    turnId: "tu_1",
    role: "assistant",
    content: status === "completed" ? "最终答案" : "",
    blocks: [],
    usedSkills: [],
    status,
    seq: 2,
    createdAt: 1,
  };
}

afterEach(() => {
  vi.useRealTimers();
  editMutate.mockReset();
});

describe("useChatTurnActions edit-resend tracking", () => {
  it("keeps live tracking while a thinking model has not emitted text", async () => {
    vi.useFakeTimers();
    const store = new ChatStreamStore();
    const trackTurn = vi.fn((turnId: string, afterSeq?: number) => {
      store.beginTracking(turnId, afterSeq);
    });
    const refetchMessages = vi.fn(async () => ({
      data: { items: [assistant("streaming")] },
    }));
    const { result } = renderHook(() => useChatTurnActions({
      threadId: "t1",
      turnId: "tu_1",
      messages: [assistant("completed")],
      trackTurn,
      store,
      refetchMessages,
      onSelectThread: vi.fn(),
      onOpenTrace: vi.fn(),
    }));
    act(() => {
      result.current.handleEditMessage(
        {
          ...assistant("completed"),
          messageId: "msg_u",
          role: "user",
          content: "新问题",
        },
        "新问题",
      );
    });
    const options = editMutate.mock.calls[0]?.[1] as {
      onSuccess?: (value: { turnId: string; eventSeq: number }) => void;
    };
    expect(options.onSuccess).toBeTypeOf("function");

    act(() => {
      options.onSuccess?.({ turnId: "tu_1", eventSeq: 50 });
      store.ingest({
        seq: 52,
        type: "message.reasoning",
        ts: 52,
        turnId: "tu_1",
        payload: { text: "先思考" },
      });
      store.flush();
    });
    expect(trackTurn).toHaveBeenCalledWith("tu_1", 50);

    await act(async () => {
      await vi.advanceTimersByTimeAsync(1_600);
    });
    expect(refetchMessages).toHaveBeenCalled();
    expect(store.getSnapshot().status).toBe("streaming");
    expect(store.getSnapshot().reasoning).toBe("先思考");
  });

  it("falls back to the completed projection if no delta arrived", async () => {
    vi.useFakeTimers();
    const store = new ChatStreamStore();
    const trackTurn = vi.fn((turnId: string, afterSeq?: number) => {
      store.beginTracking(turnId, afterSeq);
    });
    const refetchMessages = vi.fn(async () => ({
      data: { items: [assistant("completed")] },
    }));
    const { result } = renderHook(() => useChatTurnActions({
      threadId: "t1",
      turnId: "tu_1",
      messages: [assistant("completed")],
      trackTurn,
      store,
      refetchMessages,
      onSelectThread: vi.fn(),
      onOpenTrace: vi.fn(),
    }));
    act(() => {
      result.current.handleEditMessage(
        {
          ...assistant("completed"),
          messageId: "msg_u",
          role: "user",
          content: "新问题",
        },
        "新问题",
      );
    });
    const options = editMutate.mock.calls[0]?.[1] as {
      onSuccess?: (value: { turnId: string; eventSeq: number }) => void;
    };
    act(() => {
      options.onSuccess?.({ turnId: "tu_1", eventSeq: 50 });
    });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1_600);
    });
    expect(store.getSnapshot().status).toBe("idle");
    expect(store.getSnapshot().turnId).toBeNull();
  });
});
