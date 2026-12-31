import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { MemoryRouter } from "react-router";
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

  it("keeps report auto-extraction off unless the user explicitly opts in", async () => {
    const fetchMock = vi.fn(async () => new Response(
      JSON.stringify({
        id: "af_report", name: "洪评报告.md", mime: "text/markdown", size: 5,
        url: "/api/v1/attachments/af_report", createdAt: 1,
        reportId: "rp_1", reportStatus: "detected",
      }),
      { status: 200, headers: { "Content-Type": "application/json" } },
    ));
    vi.stubGlobal("fetch", fetchMock);
    render(<Composer {...baseProps} threadId="th_1" />);
    const toggle = screen.getByTestId("composer-auto-extract-report");
    expect(toggle).not.toBeChecked();
    const input = screen.getByTestId("composer-file");
    const file = new File(["hello"], "洪评报告.md", { type: "text/markdown" });
    await userEvent.upload(input, file);
    await screen.findByText(/洪评报告\.md/);
    let [, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect((init.body as FormData).get("autoExtract")).toBeNull();
    expect((init.body as FormData).get("mode")).toBe("act");
    await userEvent.click(toggle);
    expect(toggle).toBeChecked();
    await userEvent.upload(input, file);
    await vi.waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(2));
    [, init] = fetchMock.mock.calls[1] as unknown as [string, RequestInit];
    expect((init.body as FormData).get("autoExtract")).toBe("true");
    await waitFor(() => expect(toggle).not.toBeChecked());
    vi.unstubAllGlobals();
  });

  it("disables report auto-extraction outside Act and explains why", () => {
    const { rerender } = render(
      <Composer {...baseProps} threadId="th_1" mode="plan" />,
    );
    const toggle = screen.getByTestId("composer-auto-extract-report");
    expect(toggle).toBeDisabled();
    expect(screen.getByTestId("auto-extract-disabled-reason"))
      .toHaveTextContent("仅 Act 模式");
    rerender(<Composer {...baseProps} threadId="th_1" mode="act" />);
    expect(toggle).toBeEnabled();
  });

  it("shows why an explicit report extraction was blocked", async () => {
    let call = 0;
    const fetchMock = vi.fn(async () => {
      call += 1;
      return new Response(JSON.stringify({
        id: "af_report", name: "洪评报告.md", mime: "text/markdown", size: 5,
        url: "/api/v1/attachments/af_report", createdAt: 1,
        reportId: "rp_1",
        reportStatus: call === 1 ? "detected" : "blocked_by_tool_switch",
      }), { status: 200, headers: { "Content-Type": "application/json" } });
    });
    vi.stubGlobal("fetch", fetchMock);
    const onNotice = vi.fn();
    render(
      <Composer
        {...baseProps}
        threadId="th_1"
        mode="act"
        onNotice={onNotice}
      />,
    );
    const input = screen.getByTestId("composer-file");
    const file = new File(["hello"], "洪评报告.md", { type: "text/markdown" });
    await userEvent.upload(input, file);
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(1));
    await userEvent.click(screen.getByTestId("composer-auto-extract-report"));
    await userEvent.upload(input, file);
    await waitFor(() => expect(onNotice).toHaveBeenCalledWith(
      expect.stringContaining("当前专家关闭了报告提取工具"),
    ));
    expect(screen.getByTestId("composer-auto-extract-report")).not.toBeChecked();
    vi.unstubAllGlobals();
  });

  it("shows attachment sync errors and retries the failed post-processing", async () => {
    let call = 0;
    const fetchMock = vi.fn(async () => {
      call += 1;
      const body = call === 1
        ? {
            id: "af_err", name: "a.txt", mime: "text/plain", size: 5,
            url: "/api/v1/attachments/af_err", createdAt: 1,
            workspaceError: "DISK_FULL: disk full",
          }
        : {
            id: "af_err", name: "a.txt", mime: "text/plain", size: 5,
            url: "/api/v1/attachments/af_err", createdAt: 1,
            workspacePath: "uploads/stable-a.txt",
          };
      return new Response(JSON.stringify(body), {
        status: 200, headers: { "Content-Type": "application/json" },
      });
    });
    vi.stubGlobal("fetch", fetchMock);
    render(<Composer {...baseProps} threadId="th_1" />);
    const input = screen.getByTestId("composer-file");
    await userEvent.upload(
      input, new File(["hello"], "a.txt", { type: "text/plain" }),
    );
    expect(await screen.findByTestId("attachment-sync-errors"))
      .toHaveTextContent("DISK_FULL");
    await userEvent.click(screen.getByLabelText("重试附件处理 a.txt"));
    await vi.waitFor(() => {
      expect(screen.queryByTestId("attachment-sync-errors")).toBeNull();
    });
    const [url, init] = fetchMock.mock.calls[1] as unknown as [
      string, RequestInit,
    ];
    expect(url).toContain("/api/v1/attachments/af_err/retry");
    expect(JSON.parse(String(init.body))).toMatchObject({
      threadId: "th_1", mode: "act",
    });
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

  it("renders slash commands from the registry and builds help from it", async () => {
    const onNotice = vi.fn();
    render(
      <Composer
        {...baseProps}
        onNotice={onNotice}
        slashCommands={[
          {
            name: "new", usage: "/new", title: "新建会话",
            description: "新建一个会话", action: "new_thread",
          },
          {
            name: "plan", usage: "/plan", title: "计划模式",
            description: "先给出执行计划，再动手", action: "set_mode",
            mode: "plan",
          },
          {
            name: "help", usage: "/help", title: "帮助",
            description: "查看可用命令", action: "help",
          },
        ]}
      />,
    );
    const box = screen.getByLabelText("消息输入框");
    await userEvent.type(box, "/");
    expect(screen.getByText("/new")).toBeInTheDocument();
    expect(screen.getByText("先给出执行计划，再动手")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: /\/help/ }));
    expect(onNotice).toHaveBeenCalledWith(expect.stringContaining("/new 新建会话"));
    expect(onNotice).toHaveBeenCalledWith(expect.stringContaining("/help 帮助"));
  });

  it("runs the registry /compact command through onCompact", async () => {
    const onCompact = vi.fn();
    render(
      <Composer
        {...baseProps}
        onCompact={onCompact}
        slashCommands={[{
          name: "compact", usage: "/compact", title: "压缩上下文",
          description: "压缩较早的上下文并保留关键引用", action: "compact",
        }]}
      />,
    );
    await userEvent.type(screen.getByLabelText("消息输入框"), "/");
    await userEvent.click(screen.getByRole("button", { name: /\/compact/ }));
    expect(onCompact).toHaveBeenCalledTimes(1);
  });

  it("runs registry mode commands against the composer mode", async () => {
    const onModeChange = vi.fn();
    const onNotice = vi.fn();
    render(
      <Composer
        {...baseProps}
        onModeChange={onModeChange}
        onNotice={onNotice}
        slashCommands={[{
          name: "plan", usage: "/plan", title: "计划模式",
          description: "先给出执行计划，再动手", action: "set_mode", mode: "plan",
        }]}
      />,
    );
    await userEvent.type(screen.getByLabelText("消息输入框"), "/");
    await userEvent.click(screen.getByRole("button", { name: /\/plan/ }));
    expect(onModeChange).toHaveBeenCalledWith("plan");
    expect(onNotice).toHaveBeenCalledWith(expect.stringContaining("Plan 模式"));
  });

  it("rewrites the draft through text assist and keeps errors inline", async () => {
    const onTextAssist = vi.fn(async () => "润色后的输入");
    const { rerender } = render(
      <Composer {...baseProps} onTextAssist={onTextAssist} />,
    );
    const box = screen.getByLabelText("消息输入框");
    await userEvent.type(box, "原始输入");
    await userEvent.click(screen.getByTestId("composer-assist-polish"));
    expect(onTextAssist).toHaveBeenCalledWith("原始输入", "polish");
    expect(box).toHaveValue("润色后的输入");

    const failing = vi.fn(async () => {
      throw new Error("模型不可用");
    });
    rerender(<Composer {...baseProps} onTextAssist={failing} />);
    await userEvent.clear(screen.getByLabelText("消息输入框"));
    await userEvent.type(screen.getByLabelText("消息输入框"), "保留我");
    await userEvent.click(screen.getByTestId("composer-assist-shorten"));
    expect(failing).toHaveBeenCalledWith("保留我", "shorten");
    expect(screen.getByRole("alert")).toHaveTextContent("文本处理失败：模型不可用");
    expect(screen.getByLabelText("消息输入框")).toHaveValue("保留我");
  });

  it("shows effective connector selection and disables inactive connectors", async () => {
    const onClear = vi.fn();
    const connectors = [
      {
        instanceId: "ci_a", displayName: "连接器A",
        status: "active", defaultOpen: true, configured: true,
      },
      {
        instanceId: "ci_b", displayName: "连接器B",
        status: "disabled", defaultOpen: false, configured: false,
      },
    ] as unknown as ComposerProps["connectors"];
    render(
      <MemoryRouter>
        <Composer
          {...baseProps}
          connectors={connectors}
          connectorIds={["ci_a"]}
          onClearConnectors={onClear}
        />
      </MemoryRouter>,
    );
    await userEvent.click(screen.getByTestId("composer-plus"));
    const row = screen.getByTestId("composer-connectors");
    expect(row).toHaveTextContent("1 个");
    await userEvent.click(row);
    expect(screen.getByRole("checkbox", { name: /连接器A/ })).toBeChecked();
    expect(screen.getByRole("checkbox", { name: /连接器A/ })).toBeEnabled();
    expect(screen.getByRole("checkbox", { name: /连接器B/ })).toBeDisabled();
    await userEvent.click(screen.getByTestId("composer-connectors-clear"));
    expect(onClear).toHaveBeenCalledTimes(1);
  });
});
