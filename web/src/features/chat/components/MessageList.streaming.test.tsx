import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { ChatStreamSnapshot } from "../streamStore";
import type { Message } from "@/lib/api/wire";
import { MessageList } from "./MessageList";

function snapshot(patch: Partial<ChatStreamSnapshot>): ChatStreamSnapshot {
  return {
    turnId: null,
    status: "idle",
    text: "",
    reasoning: "",
    userMessageId: null,
    connection: "open",
    pendingUser: null,
    lastEventSeq: 0,
    ...patch,
  };
}

function msg(
  messageId: string,
  turnId: string,
  role: Message["role"],
  content: string,
  blocks?: Message["blocks"],
): Message {
  return {
    messageId,
    threadId: "th",
    turnId,
    role,
    content,
    blocks,
    status: "completed",
    seq: 1,
    createdAt: 1,
  };
}

function renderList(
  messages: Message[],
  snap: ChatStreamSnapshot,
  agentName?: string,
) {
  return render(
    <MemoryRouter>
      <MessageList
        messages={messages}
        snapshot={snap}
        onScrollRef={() => undefined}
        agentName={agentName}
      />
    </MemoryRouter>,
  );
}

afterEach(() => {
  vi.useRealTimers();
});

describe("MessageList immediate streaming feedback", () => {
  it("shows a generating placeholder right after the optimistic send", () => {
    renderList(
      [msg("m1", "tu_0", "user", "旧问题"), msg("a1", "tu_0", "assistant", "旧回答")],
      snapshot({
        status: "optimistic",
        pendingUser: { id: "pending-1", content: "新问题" },
      }),
      "通用专家",
    );
    expect(screen.getAllByTestId("bubble-user").at(-1)).toHaveTextContent("新问题");
    expect(screen.getAllByTestId("bubble-assistant").length).toBeGreaterThan(0);
    expect(screen.getByTestId("generating-indicator")).toHaveTextContent("生成中");
  });

  it("renders streamed reasoning before any answer text arrives", () => {
    const messages = [
      msg("m1", "tu_1", "user", "旧问题"),
      msg("a1", "tu_1", "assistant", "旧回答"),
      msg("m2", "tu_2", "user", "新问题"),
    ];
    renderList(
      messages,
      snapshot({
        turnId: "tu_2",
        userMessageId: "m2",
        status: "streaming",
        text: "",
        reasoning: "先确认问题指向，再给出结论。",
      }),
    );
    expect(screen.getByText("先确认问题指向，再给出结论。")).toBeInTheDocument();
    expect(screen.getByText("思考中…")).toBeInTheDocument();
    expect(screen.getByTestId("generating-indicator")).toBeInTheDocument();
  });

  it("keeps the live reasoning when history already holds an empty assistant row", () => {
    const messages = [
      msg("m2", "tu_2", "user", "新问题"),
      msg("a2", "tu_2", "assistant", ""),
    ];
    renderList(
      messages,
      snapshot({
        turnId: "tu_2",
        userMessageId: "m2",
        status: "streaming",
        text: "",
        reasoning: "这段思考来自流式事件",
      }),
    );
    expect(screen.getAllByTestId("bubble-assistant")).toHaveLength(1);
    expect(screen.getByText("这段思考来自流式事件")).toBeInTheDocument();
    expect(screen.getByTestId("generating-indicator")).toBeInTheDocument();
  });
});
