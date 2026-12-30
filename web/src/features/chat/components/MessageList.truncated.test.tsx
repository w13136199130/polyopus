import { fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { describe, expect, it, vi } from "vitest";
import type { ChatStreamSnapshot } from "../streamStore";
import type { Message } from "@/lib/api/wire";
import { MessageList } from "./MessageList";

function snapshot(patch: Partial<ChatStreamSnapshot> = {}): ChatStreamSnapshot {
  return {
    turnId: null,
    status: "idle",
    text: "",
    reasoning: "",
    finishReason: "",
    userMessageId: null,
    connection: "open",
    pendingUser: null,
    lastEventSeq: 0,
    ...patch,
  };
}

function messages(finishReason?: string): Message[] {
  return [
    {
      messageId: "m1",
      threadId: "th",
      turnId: "tu_1",
      role: "user",
      content: "写一份长报告",
      status: "completed",
      seq: 1,
      createdAt: 1,
    },
    {
      messageId: "a1",
      threadId: "th",
      turnId: "tu_1",
      role: "assistant",
      content: "报告的开头",
      status: "completed",
      finishReason,
      seq: 2,
      createdAt: 2,
    },
  ];
}

function renderList(
  list: Message[],
  props: {
    snapshot?: ChatStreamSnapshot;
    onContinue?: (turnId: string) => void;
    turnActive?: boolean;
    latestTurnId?: string | null;
  } = {},
) {
  return render(
    <MemoryRouter>
      <MessageList
        messages={list}
        snapshot={props.snapshot ?? snapshot()}
        onScrollRef={() => undefined}
        latestTurnId={props.latestTurnId ?? "tu_1"}
        turnActive={props.turnActive}
        onContinue={props.onContinue}
      />
    </MemoryRouter>,
  );
}

describe("MessageList truncated answers", () => {
  it("shows a truncation banner and continues the newest idle turn", () => {
    const onContinue = vi.fn();
    renderList(messages("length"), { onContinue });
    expect(screen.getByTestId("truncated-banner")).toHaveTextContent("已截断");
    fireEvent.click(screen.getByTestId("continue-generating"));
    expect(onContinue).toHaveBeenCalledWith("tu_1");
  });

  it("does not offer continue for stop, an active turn, or an older turn", () => {
    const onContinue = vi.fn();
    const first = renderList(messages("stop"), { onContinue });
    expect(screen.queryByTestId("truncated-banner")).toBeNull();
    first.unmount();

    const second = renderList(messages("length"), { onContinue, turnActive: true });
    expect(screen.getByTestId("truncated-banner")).toBeInTheDocument();
    expect(screen.queryByTestId("continue-generating")).toBeNull();
    second.unmount();

    renderList(messages("length"), { onContinue, latestTurnId: "tu_other" });
    expect(screen.queryByTestId("continue-generating")).toBeNull();
  });

  it("uses the live finish_reason while the projection catches up", () => {
    renderList(messages(undefined), {
      snapshot: snapshot({
        turnId: "tu_1",
        status: "finished",
        finishReason: "length",
      }),
      onContinue: vi.fn(),
    });
    expect(screen.getByTestId("truncated-banner")).toBeInTheDocument();
  });
});
