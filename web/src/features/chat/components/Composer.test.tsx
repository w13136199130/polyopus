import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { describe, expect, it, vi } from "vitest";
import { Composer, type ComposerProps } from "./Composer";

const baseProps: ComposerProps = {
  disabled: false,
  status: "idle",
  restoredInput: null,
  onConsumedRestore: () => undefined,
  onSend: () => undefined,
  modelLabel: "FakeModel",
  models: [],
  modelValue: "",
  onModelChange: () => undefined,
  kbs: [],
  kbIds: [],
  onToggleKb: () => undefined,
  connectors: [],
  connectorIds: [],
  onToggleConnector: () => undefined,
  experts: [],
  subagents: [],
  subagentIds: [],
  onToggleSubagent: () => undefined,
  approvalPolicy: "ask",
  onApprovalPolicyChange: () => undefined,
  mode: "act",
  onModeChange: () => undefined,
  onNewThread: () => undefined,
  onExport: () => undefined,
};

function Harness(props: { disabled?: boolean; restored?: string | null }) {
  const [restored, setRestored] = useState<string | null>(props.restored ?? null);
  const onSend = vi.fn();
  return (
    <Composer
      {...baseProps}
      disabled={props.disabled ?? false}
      restoredInput={restored}
      onConsumedRestore={() => setRestored(null)}
      onSend={onSend}
    />
  );
}

describe("Composer", () => {
  it("Enter sends trimmed content and clears the input", async () => {
    const onSend = vi.fn();
    render(<Composer {...baseProps} onSend={onSend} />);
    const box = screen.getByLabelText("消息输入框");
    await userEvent.type(box, "  你好  ");
    await userEvent.keyboard("{Enter}");
    expect(onSend).toHaveBeenCalledWith("你好");
    expect(box).toHaveValue("");
  });

  it("Shift+Enter inserts a newline instead of sending", async () => {
    const onSend = vi.fn();
    render(<Composer {...baseProps} onSend={onSend} />);
    await userEvent.type(screen.getByLabelText("消息输入框"), "a{Shift>}{Enter}{/Shift}b");
    expect(onSend).not.toHaveBeenCalled();
    expect(screen.getByLabelText("消息输入框")).toHaveValue("a\nb");
  });

  it("disabled composer cannot send", async () => {
    const onSend = vi.fn();
    render(
      <Composer
        {...baseProps}
        disabled
        status="streaming"
        onSend={onSend}
      />,
    );
    const box = screen.getByLabelText("消息输入框");
    expect(box).toBeDisabled();
    expect(screen.getByRole("button", { name: "发送" })).toBeDisabled();
    expect(onSend).not.toHaveBeenCalled();
  });

  it("Enter queues instead of sending while a turn streams", async () => {
    const onSend = vi.fn();
    const onQueue = vi.fn();
    render(
      <Composer
        {...baseProps}
        streaming
        onQueue={onQueue}
        onSend={onSend}
      />,
    );
    const box = screen.getByLabelText("消息输入框");
    await userEvent.type(box, "接下来再补一个测试");
    await userEvent.keyboard("{Enter}");
    expect(onQueue).toHaveBeenCalledWith("接下来再补一个测试");
    expect(onSend).not.toHaveBeenCalled();
    expect(box).toHaveValue("");
  });

  it("renders queued chips and removes one by index", async () => {
    const onRemoveQueued = vi.fn();
    render(
      <Composer
        {...baseProps}
        queued={["第一条", "第二条"]}
        onRemoveQueued={onRemoveQueued}
      />,
    );
    expect(screen.getByTestId("composer-queue")).toHaveTextContent("第一条");
    await userEvent.click(screen.getByLabelText("撤回队列消息 2"));
    expect(onRemoveQueued).toHaveBeenCalledWith(1);
  });

  it("uploads attachments through /attachments and sends their ids", async () => {
    const fetchMock = vi.fn(async () => new Response(
      JSON.stringify({
        id: "af_1", name: "a.txt", mime: "text/plain", size: 5,
        url: "/api/v1/attachments/af_1", createdAt: 1,
      }),
      { status: 200, headers: { "Content-Type": "application/json" } },
    ));
    vi.stubGlobal("fetch", fetchMock);
    const onSend = vi.fn();
    render(
      <Composer {...baseProps} threadId="th_1" onSend={onSend} />,
    );
    const input = screen.getByTestId("composer-file");
    const file = new File(["hello"], "a.txt", { type: "text/plain" });
    await userEvent.upload(input, file);
    expect(await screen.findByText(/a\.txt/)).toBeInTheDocument();
    await userEvent.type(screen.getByLabelText("消息输入框"), "看一下");
    await userEvent.keyboard("{Enter}");
    expect(onSend).toHaveBeenCalledWith("看一下", ["af_1"]);
    const [url, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe("/api/v1/attachments");
    expect(init.method).toBe("POST");
    expect(init.body).toBeInstanceOf(FormData);
    expect((init.body as FormData).get("threadId")).toBe("th_1");
    vi.unstubAllGlobals();
  });

  it("renders queued objects with pending ack status", () => {
    render(
      <Composer
        {...baseProps}
        queued={[{ key: "steer-1", text: "服务端插话", status: "queued" }]}
      />,
    );
    expect(screen.getByTestId("composer-queue")).toHaveTextContent("服务端插话");
  });

  it("restored input lands back in the box (rollback never swallows text)", async () => {
    render(<Harness restored="没发出去的话" />);
    const box = screen.getByLabelText("消息输入框");
    await screen.findByLabelText("消息输入框");
    expect(box).toHaveValue("没发出去的话");
  });
});
