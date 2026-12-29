import { fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { describe, expect, it, vi } from "vitest";
import { ChatColumnTopNotices } from "./ChatPageNotices";

function renderNotices(extra: {
  streamStatus?: "error" | "failed";
  streamError?: { code?: string; message: string; retryable: boolean } | null;
  onRetryStream?: () => void;
} = {}) {
  return render(
    <MemoryRouter>
      <ChatColumnTopNotices
        reconnecting={false}
        threadReadOnly={false}
        canWrite
        streamStatus={extra.streamStatus}
        streamError={extra.streamError}
        onRetryStream={extra.onRetryStream}
      />
    </MemoryRouter>,
  );
}

describe("ChatColumnTopNotices D-16 stream errors", () => {
  it("shows retryable error banner and invokes retry", () => {
    const retry = vi.fn();
    renderNotices({
      streamStatus: "error",
      streamError: { code: "STREAM_ERROR", message: "流式连接中断", retryable: true },
      onRetryStream: retry,
    });
    const banner = screen.getByTestId("stream-error");
    expect(banner).toHaveTextContent("生成中断");
    expect(banner).toHaveTextContent("流式连接中断");
    expect(banner).toHaveTextContent("STREAM_ERROR");
    fireEvent.click(screen.getByTestId("stream-error-retry"));
    expect(retry).toHaveBeenCalledTimes(1);
  });

  it("shows failed state without retry when non-retryable", () => {
    renderNotices({
      streamStatus: "failed",
      streamError: { message: "模型执行失败", retryable: false },
      onRetryStream: vi.fn(),
    });
    expect(screen.getByTestId("stream-error")).toHaveTextContent("本轮生成失败");
    expect(screen.queryByTestId("stream-error-retry")).toBeNull();
  });

  it("shows actionable guidance and model config link for model errors", () => {
    renderNotices({
      streamStatus: "failed",
      streamError: {
        code: "MODEL_NOT_CONFIGURED",
        message: "模型未配置",
        retryable: false,
      },
    });
    const banner = screen.getByTestId("stream-error");
    expect(banner).toHaveTextContent("请先在管理端配置可用模型，再重试。");
    expect(banner).toHaveTextContent("配置模型");
  });
});
