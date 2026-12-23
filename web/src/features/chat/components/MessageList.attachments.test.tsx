import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { describe, expect, it } from "vitest";
import type { ChatStreamSnapshot } from "../streamStore";
import type { Message } from "@/lib/api/wire";
import { MessageList } from "./MessageList";

function snapshot(): ChatStreamSnapshot {
  return {
    turnId: null,
    status: "idle",
    text: "",
    reasoning: "",
    userMessageId: null,
    connection: "open",
    pendingUser: null,
    lastEventSeq: 0,
  };
}

describe("MessageList image attachments", () => {
  it("renders the display derivative thumbnail linked to the original", () => {
    const message: Message = {
      messageId: "m_img",
      threadId: "th",
      turnId: "tu_1",
      role: "user",
      content: "看图",
      blocks: [
        { type: "text", text: "看图" },
        {
          type: "file",
          attachmentId: "af_1",
          name: "photo.png",
          mime: "image/png",
          size: 12345,
          url: "/api/v1/attachments/af_1",
          displayUrl: "/api/v1/attachments/af_1?display=1",
          width: 3840,
          height: 2160,
          resized: true,
        },
      ],
      status: "completed",
      seq: 1,
      createdAt: 1,
    };
    render(
      <MemoryRouter>
        <MessageList
          messages={[message]}
          snapshot={snapshot()}
          onScrollRef={() => undefined}
        />
      </MemoryRouter>,
    );
    const thumb = screen.getByTestId("attachment-thumb");
    expect(thumb.getAttribute("src")).toBe("/api/v1/attachments/af_1?display=1");
    const link = thumb.closest("a");
    expect(link?.getAttribute("href")).toBe("/api/v1/attachments/af_1");
    expect(link?.getAttribute("title")).toContain("3840×2160");
    expect(link?.getAttribute("title")).toContain("缩略图");
  });
});
