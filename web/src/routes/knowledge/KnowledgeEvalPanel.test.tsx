import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import type { KnowledgeEvalResult } from "@/lib/api/wire";
import { KnowledgeEvalPanel, parseGoldenLines } from "./KnowledgeEvalPanel";

const { evaluateMock } = vi.hoisted(() => ({ evaluateMock: vi.fn() }));

vi.mock("@/features/knowledge/api", () => ({
  useEvalKb: () => ({ mutateAsync: evaluateMock, isPending: false }),
}));

const result: KnowledgeEvalResult = {
  kbId: "kb_1",
  mode: "lexical",
  k: 5,
  total: 2,
  recallAtK: 1,
  mrr: 0.75,
  faithfulness: 0.4,
  latencyMs: 12,
  thresholds: { recallAtK: 0.8, mrr: 0.6 },
  passed: true,
  cases: [
    {
      query: "备份保留多少份",
      expected: "七份",
      rank: 1,
      recall: true,
      reciprocalRank: 1,
      faithfulness: 0.5,
      durationMs: 3,
      hits: [],
    },
    {
      query: "升级命令",
      expected: "migrate",
      rank: 2,
      recall: true,
      reciprocalRank: 0.5,
      faithfulness: 0.3,
      durationMs: 4,
      hits: [],
    },
  ],
};

describe("parseGoldenLines", () => {
  it("accepts arrow/tab/pipe separators and reports malformed lines", () => {
    const parsed = parseGoldenLines(
      "# 注释\n备份保留多少份 => 七份\n升级命令\tmigrate\n权限\t| private\n坏行",
    );
    expect(parsed.cases).toEqual([
      { query: "备份保留多少份", expected: "七份" },
      { query: "升级命令", expected: "migrate" },
      { query: "权限", expected: "private" },
    ]);
    expect(parsed.errors).toEqual(["第 5 行需要「问题 => 期望片段」"]);
  });
});

describe("KnowledgeEvalPanel", () => {
  it("runs the golden set and renders metrics", async () => {
    evaluateMock.mockResolvedValue(result);
    render(<KnowledgeEvalPanel kbId="kb_1" mode="lexical" />);
    const input = screen.getByTestId("kb-eval-cases");
    await userEvent.type(input, "备份保留多少份 => 七份");
    await userEvent.click(screen.getByTestId("kb-eval-run"));
    await waitFor(() => expect(evaluateMock).toHaveBeenCalled());
    expect(evaluateMock).toHaveBeenCalledWith({
      cases: [{ query: "备份保留多少份", expected: "七份" }],
      topK: 5,
      mode: "lexical",
    });
    expect(await screen.findByTestId("kb-eval-result")).toBeInTheDocument();
    expect(screen.getByTestId("kb-eval-recall")).toHaveTextContent("recall@5 100%");
    expect(screen.getByTestId("kb-eval-mrr")).toHaveTextContent("MRR 0.75");
    expect(screen.getByTestId("kb-eval-faithfulness"))
      .toHaveTextContent("faithfulness 40%");
    expect(screen.getByTestId("kb-eval-verdict")).toHaveTextContent("达标");
  });

  it("rejects malformed golden lines without calling the API", async () => {
    evaluateMock.mockClear();
    render(<KnowledgeEvalPanel kbId="kb_1" mode="lexical" />);
    await userEvent.type(screen.getByTestId("kb-eval-cases"), "没有分隔符");
    await userEvent.click(screen.getByTestId("kb-eval-run"));
    expect(await screen.findByTestId("kb-eval-error")).toHaveTextContent(
      "第 1 行需要",
    );
    expect(evaluateMock).not.toHaveBeenCalled();
  });
});
