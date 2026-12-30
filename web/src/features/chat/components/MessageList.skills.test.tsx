import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { describe, expect, it } from "vitest";
import type { ChatStreamSnapshot } from "../streamStore";
import type { Message } from "@/lib/api/wire";
import { MessageList } from "./MessageList";

const snapshot: ChatStreamSnapshot = {
  turnId: null,
  status: "idle",
  text: "",
  reasoning: "",
  userMessageId: null,
  connection: "closed",
  pendingUser: null,
  lastEventSeq: 0,
};

const messages: Message[] = [{
  messageId: "msg_1",
  threadId: "th_1",
  turnId: "tu_1",
  role: "assistant",
  content: "已按发布手册处理。",
  blocks: [{ type: "text", text: "已按发布手册处理。" }],
  usedSkills: [{
    usageId: 1,
    skillId: "sk_1",
    skillName: "发布手册",
    skillVersion: "1.0.0",
    contentHash: "hash",
    threadId: "th_1",
    turnId: "tu_1",
    runId: "run_1",
    agentId: "ag_1",
    reason: "skill.read",
    createdAt: 1_700_000_000,
  }],
  status: "completed",
  seq: 1,
  createdAt: 1_700_000_000,
}];

describe("MessageList skill usage", () => {
  it("shows the skills used in a turn and links to the skill detail", () => {
    render(
      <MemoryRouter>
        <MessageList
          messages={messages}
          snapshot={snapshot}
          onScrollRef={() => undefined}
        />
      </MemoryRouter>,
    );
    const chip = screen.getByTestId("message-skill-chip");
    expect(chip).toHaveTextContent("发布手册");
    expect(chip).toHaveAttribute(
      "href", "/personalization?tab=skills&skill=sk_1",
    );
    expect(screen.getByTestId("message-skills")).toHaveTextContent("本轮技能");
  });
});
