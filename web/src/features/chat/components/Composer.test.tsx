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
  permissionMode: "workspace",
  onPermissionChange: () => undefined,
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

  it("lets the agent decide extraction from the message instead of an upload checkbox", async () => {
    const onNotice = vi.fn();
    const fetchMock = vi.fn(async () => new Response(
      JSON.stringify({
        id: "af_report", name: "洪评报告.md", mime: "text/markdown", size: 5,
        url: "/api/v1/attachments/af_report", createdAt: 1,
        reportId: "rp_1", reportStatus: "detected",
      }),
      { status: 200, headers: { "Content-Type": "application/json" } },
    ));
    vi.stubGlobal("fetch", fetchMock);
    const onSend = vi.fn();
    render(
      <Composer
        {...baseProps}
        threadId="th_1"
        onNotice={onNotice}
        onSend={onSend}
      />,
    );
    expect(screen.queryByTestId("composer-auto-extract-report")).toBeNull();
    const input = screen.getByTestId("composer-file");
    const file = new File(["hello"], "洪评报告.md", { type: "text/markdown" });
    await userEvent.upload(input, file);
    await screen.findByText(/洪评报告\.md/);
    const [, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect((init.body as FormData).get("autoExtract")).toBeNull();
    expect((init.body as FormData).get("mode")).toBeNull();
    await waitFor(() => expect(onNotice).toHaveBeenCalledWith(
      expect.stringContaining("发送后会根据你的指令自动决定是否调用提取工具"),
    ));
    // Uploading the report without typing should still give the agent an
    // explicit extraction request, not an empty user message.
    await userEvent.click(screen.getByRole("button", { name: "发送" }));
    expect(onSend).toHaveBeenCalledWith(
      "请提取这份洪评报告并输出结果。", ["af_report"],
    );
    vi.unstubAllGlobals();
  });

  it("explains that view-only permission does not extract a report", async () => {
    const fetchMock = vi.fn(async () => new Response(
      JSON.stringify({
        id: "af_report", name: "洪评报告.md", mime: "text/markdown", size: 5,
        url: "/api/v1/attachments/af_report", createdAt: 1,
        reportId: "rp_1", reportStatus: "detected",
      }),
      { status: 200, headers: { "Content-Type": "application/json" } },
    ));
    vi.stubGlobal("fetch", fetchMock);
    const onNotice = vi.fn();
    render(
      <Composer
        {...baseProps}
        threadId="th_1"
        permissionMode="read"
        onNotice={onNotice}
      />,
    );
    const input = screen.getByTestId("composer-file");
    const file = new File(["hello"], "洪评报告.md", { type: "text/markdown" });
    await userEvent.upload(input, file);
    await waitFor(() => expect(onNotice).toHaveBeenCalledWith(
      expect.stringContaining("当前是仅可查看权限，不会执行提取"),
    ));
    expect(screen.queryByTestId("composer-auto-extract-report")).toBeNull();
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
      threadId: "th_1", scope: "user",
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

  it("shows usage and context in the composer footer like Harness", async () => {
    const onOpenContext = vi.fn();
    render(
      <Composer
        {...baseProps}
        threadId="th_1"
        roundCount={3}
        usage={{
          input: 132462, output: 4418, cached: 102400, costMicros: 115900,
        }}
        contextUsage={{ used: 3500, window: 10000 }}
        onOpenContext={onOpenContext}
      />,
    );
    const card = screen.getByTestId("composer-card");
    const strip = screen.getByTestId("chat-usage");
    expect(card).not.toContainElement(strip);
    expect(strip).toHaveTextContent("3 轮");
    expect(strip).toHaveTextContent("总计");
    expect(strip).toHaveTextContent("137k tok");
    expect(strip).toHaveTextContent("缓存命中");
    expect(strip).toHaveTextContent("77%");
    await userEvent.hover(strip);
    const popover = await screen.findByTestId("chat-status-popover");
    expect(popover).toHaveTextContent("会话统计");
    expect(popover).toHaveTextContent("132,462");
    expect(popover).toHaveTextContent("4,418");
    expect(popover).toHaveTextContent("未缓存输入");
    expect(popover).toHaveTextContent("缓存读取");
    expect(popover).toHaveTextContent("77%");
    expect(popover).toHaveTextContent("¥0.1159");
    const button = screen.getByTestId("chat-context-open");
    expect(button).toHaveAttribute("data-context-percent", "35");
    expect(button).toHaveAttribute("data-context-window", "10000");
    expect(button).toHaveAttribute("data-context-state", "measured");
    expect(button).toHaveAttribute("aria-label", "上下文用量 35%");
    expect(button).toHaveAttribute(
      "title",
      "上下文用量 35%：3,500 / 10,000 tokens · 点击查看上下文构成与压缩",
    );
    expect(button).toHaveTextContent("35%");
    await userEvent.click(button);
    expect(onOpenContext).toHaveBeenCalledTimes(1);
  });

  it("marks estimated context and unknown-window usage honestly in the footer", () => {
    const { rerender } = render(
      <Composer
        {...baseProps}
        contextUsage={{ used: 3500, window: 10000, estimated: true }}
        onOpenContext={vi.fn()}
      />,
    );
    const button = screen.getByTestId("chat-context-open");
    expect(button).toHaveTextContent("≈35%");
    expect(button).toHaveAttribute("aria-label", "估算上下文用量 35%");
    expect(button).toHaveAttribute(
      "title",
      "估算上下文用量 35%：3,500 / 10,000 tokens · 点击查看上下文构成与压缩",
    );

    rerender(
      <Composer
        {...baseProps}
        contextUsage={{ used: 1200, window: 0 }}
        onOpenContext={vi.fn()}
      />,
    );
    const unknown = screen.getByTestId("chat-context-open");
    expect(unknown).toHaveAttribute("data-context-state", "usage-only");
    expect(unknown).toHaveAttribute("aria-label", "已用 1.2k tokens");
    expect(unknown).toHaveTextContent("1.2k tok");
    expect(unknown).not.toHaveTextContent("0%");
  });

  it("hides the status strip and context trigger for an empty conversation", () => {
    render(
      <Composer
        {...baseProps}
        onOpenContext={vi.fn()}
      />,
    );
    expect(screen.queryByTestId("chat-usage")).toBeNull();
    expect(screen.queryByTestId("chat-context-open")).toBeNull();
  });

  it("exposes permission and filterable model dropdowns in the chat composer", async () => {
    const onPermissionChange = vi.fn();
    const onModelChange = vi.fn();
    render(
      <MemoryRouter>
        <Composer
          {...baseProps}
          onPermissionChange={onPermissionChange}
          models={[
            {
              modelId: "m_deepseek", name: "deepseek-chat",
              provider: "DeepSeek", configured: true,
            },
            {
              modelId: "m_qwen", name: "qwen-plus",
              provider: "Qwen", configured: true,
            },
          ]}
          modelValue="deepseek-chat"
          onModelChange={onModelChange}
        />
      </MemoryRouter>,
    );
    expect(screen.getByTestId("composer-permission")).toHaveTextContent("工作区内修改");
    expect(screen.getByTestId("composer-model")).toHaveTextContent("deepseek-chat");

    await userEvent.click(screen.getByTestId("composer-permission"));
    expect(screen.getByTestId("composer-permission-read")).toHaveTextContent("仅可查看");
    expect(screen.getByTestId("composer-permission-full")).toHaveTextContent("完全权限");
    await userEvent.click(screen.getByTestId("composer-permission-read"));
    expect(onPermissionChange).toHaveBeenCalledWith("read");

    await userEvent.click(screen.getByTestId("composer-model"));
    const search = screen.getByTestId("composer-model-search");
    await userEvent.type(search, "qwen");
    expect(screen.queryByRole("button", { name: /deepseek-chat/ })).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: /qwen-plus/ }));
    expect(onModelChange).toHaveBeenCalledWith("qwen-plus");
  });
});
