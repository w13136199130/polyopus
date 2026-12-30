import { render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { ContextUsage } from "@/lib/api/wire";
import { useThreadContext } from "@/features/chat/api";
import { ContextBudgetDialog } from "./ContextBudgetDialog";

vi.mock("@/features/chat/api", () => ({
  useThreadContext: vi.fn(),
  useCompactThread: vi.fn(() => ({ mutate: vi.fn(), isPending: false })),
}));

const mockedUseThreadContext = vi.mocked(useThreadContext);

function usage(patch: Partial<ContextUsage> = {}): ContextUsage {
  return {
    threadId: "th",
    window: 1000,
    used: 420,
    segments: [
      { name: "system", tokens: 100, budget: 744 },
      { name: "tools", tokens: 120, budget: 744 },
      { name: "knowledge", tokens: 80, budget: 744 },
      { name: "recent", tokens: 120, budget: 744 },
      { name: "input", tokens: 420, budget: 744 },
      { name: "output", tokens: 256, budget: 256 },
    ],
    compactedAt: null,
    snapshotCount: 0,
    source: "manifest",
    estimated: false,
    inputBudget: 744,
    outputReserve: 256,
    outputLimit: 256,
    dropped: [
      { name: "knowledge", reason: "budget", count: 1 },
      { name: "history", reason: "budget", count: 3 },
    ],
    skipped: [],
    manifest: {
      manifestId: "cm_1",
      turnId: "tu_1234567890",
      runId: "run_1",
      round: 2,
      kind: "chat",
      model: "m",
      provider: "p",
      requestedModel: "m",
      parentManifestId: "",
      createdAt: 1,
      notice: "approval_context_changed:settings,model,context",
      degradedReason: "",
      toolsTokens: 120,
      messageCount: 4,
    },
    ...patch,
  };
}

function mockUsage(data: ContextUsage) {
  mockedUseThreadContext.mockReturnValue({
    data,
    isLoading: false,
    isError: false,
    refetch: vi.fn(),
  } as never);
}

function renderDialog(turnId?: string) {
  return render(
    <ContextBudgetDialog
      threadId="th"
      turnId={turnId}
      open
      onOpenChange={() => undefined}
      canWrite
      onNotice={() => undefined}
      onError={() => undefined}
    />,
  );
}

beforeEach(() => {
  mockedUseThreadContext.mockReset();
});

describe("ContextBudgetDialog context provenance", () => {
  it("shows the actual manifest, dropped items and approval drift", () => {
    mockUsage(usage());
    renderDialog("tu_1234567890");
    expect(mockedUseThreadContext).toHaveBeenCalledWith(
      "th", true, undefined, "tu_1234567890",
    );
    expect(screen.getByTestId("chat-context-source")).toHaveTextContent("实际模型请求");
    expect(screen.getByTestId("chat-context-manifest-turn")).toHaveTextContent(
      "tu_1234567890",
    );
    expect(screen.getByTestId("chat-context-manifest-meta")).toHaveTextContent(
      "请求模型：m · 工具定义 120 tokens",
    );
    expect(screen.getByTestId("chat-context-dropped")).toHaveTextContent(
      "已丢弃：知识依据、更早历史 ×3",
    );
    expect(screen.getByTestId("chat-context-approval-notice")).toHaveTextContent(
      "审批等待期间检测到设置/上下文变化",
    );
    expect(screen.getByTestId("chat-context-segment-tools")).toHaveTextContent("120");
  });

  it("labels an estimate as non-actual and explains why", () => {
    mockUsage(usage({
      source: "estimate",
      estimated: true,
      dropped: [],
      manifest: null,
      compactedAt: null,
      snapshotCount: 0,
    }));
    renderDialog("tu_missing");
    expect(screen.getByTestId("chat-context-source")).toHaveTextContent(
      "估算（尚未记录真实请求 manifest）",
    );
    expect(screen.getByTestId("chat-context-estimate-note")).toHaveTextContent(
      "只能按当前设置估算",
    );
    expect(screen.queryByTestId("chat-context-manifest-meta")).toBeNull();
    expect(screen.queryByTestId("chat-context-dropped")).toBeNull();
  });

  it("shows intentionally skipped context such as disabled memory", () => {
    mockUsage(usage({
      skipped: [{ name: "memory", reason: "disabled", count: 1 }],
    }));
    renderDialog("tu_1234567890");
    expect(screen.getByTestId("chat-context-skipped")).toHaveTextContent(
      "已跳过：记忆召回（已关闭）",
    );
  });
});
