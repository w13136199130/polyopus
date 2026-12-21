import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import type { MemoryHit } from "@/lib/api/wire";
import { MemoryWhyBox } from "./MemoryPanelShared";

const hit: MemoryHit = {
  atom: {
    id: "ma_1",
    kind: "preference",
    text: "回复请先给结论",
    confidence: 0.9,
    status: "active",
    source: "explicit_user",
    evidence: { by: "admin" },
    createdAt: "2026-12-18T00:00:00Z",
    updatedAt: "2026-12-18T00:00:00Z",
  },
  score: 0.87,
  retrievalMode: "hybrid",
  source: "explicit_user",
  evidence: { thread_id: "th_1", turn_id: "tu_2", by: "admin" },
  explanation: {
    mode: "hybrid",
    weights: { lexical: 0.45, vector: 0.35, recency: 0.1, confidence: 0.1 },
    components: {
      lexical: { score: 0.2, overlap: 0.2, bm25: 0.2, kindMatch: false, weight: 0.45 },
      vector: {
        score: 0.9, raw: 0.9, weight: 0.35,
        available: true, model: "bge-m3", error: null,
      },
      recency: { score: 1, ageDays: 0, weight: 0.1 },
      confidence: { score: 0.9, weight: 0.1 },
    },
    total: 0.87,
  },
};

describe("MemoryWhyBox", () => {
  it("explains source, evidence and weighted score breakdown", () => {
    render(<MemoryWhyBox hit={hit} />);
    expect(screen.getByTestId("memory-why-source")).toHaveTextContent("用户显式写入");
    const evidence = screen.getByTestId("memory-why-evidence");
    expect(evidence).toHaveTextContent("会话 th_1");
    expect(evidence).toHaveTextContent("回合 tu_2");
    expect(evidence).toHaveTextContent("记录人 admin");
    expect(screen.getByTestId("explain-lexical")).toHaveTextContent("20% × 45%");
    expect(screen.getByTestId("explain-vector")).toHaveTextContent("90% × 35%");
    expect(screen.getByTestId("explain-recency")).toHaveTextContent("100% × 10%");
    expect(screen.getByTestId("explain-confidence")).toHaveTextContent("90% × 10%");
    expect(screen.getByTestId("memory-why-total")).toHaveTextContent("混合召回");
    expect(screen.getByTestId("memory-why-total")).toHaveTextContent("0.8700");
  });

  it("reports an unavailable vector channel with its error", () => {
    render(
      <MemoryWhyBox
        hit={{
          ...hit,
          retrievalMode: "keyword",
          explanation: {
            ...hit.explanation!,
            mode: "keyword",
            components: {
              ...hit.explanation!.components,
              vector: {
                score: 0, raw: null, weight: 0,
                available: false, model: null, error: "embedding_failed",
              },
            },
          },
        }}
      />,
    );
    expect(screen.getByTestId("explain-vector"))
      .toHaveTextContent("不可用（embedding_failed）");
    expect(screen.getByTestId("memory-why-total")).toHaveTextContent("关键词召回");
  });
});
