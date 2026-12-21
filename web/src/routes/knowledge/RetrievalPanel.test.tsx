import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import type { KnowledgeBaseRow } from "@/lib/api/wire";
import { RetrievalPanel } from "./RetrievalPanel";

const active = {
  kbId: "kb_1",
  name: "测试库",
  description: "",
  chunkCount: 1,
  docCount: 1,
  ownerId: "u1",
  createdBy: "u1",
  visibility: "private",
  createdAt: 0,
  updatedAt: 0,
} as unknown as KnowledgeBaseRow;

describe("RetrievalPanel", () => {
  it("marks local-hash embedding as non-semantic in options and results", () => {
    render(
      <RetrievalPanel
        active={active}
        query="备份保留几份"
        onQuery={() => undefined}
        mode="dense"
        onMode={() => undefined}
        embeddingConfigured
        embeddingStrategy="local-hash"
        embeddingSemantic={false}
        running={false}
        onSearch={() => undefined}
        result={null}
        latencyMs={null}
      />,
    );
    expect(screen.getByTestId("kb-local-hash-note")).toHaveTextContent("非语义");
    const options = screen.getAllByRole("option", { name: /local-hash 非语义/ });
    expect(options.length).toBe(2);
  });
});

describe("RetrievalPanel gate", () => {
  it("disables semantic modes until prerequisites are ready", () => {
    render(
      <RetrievalPanel
        active={active}
        query="备份保留几份"
        onQuery={() => undefined}
        mode="lexical"
        onMode={() => undefined}
        embeddingConfigured
        embeddingStrategy="remote"
        embeddingSemantic
        featureEnabled
        prerequisitesOk={false}
        checks={[
          { id: "vector_backend", ok: false, detail: "sqlite-vec 不可用" },
        ]}
        vectorBackend={{ engine: "sqlite-vec", available: false, detail: "不可用" }}
        running={false}
        onSearch={() => undefined}
        result={null}
        latencyMs={null}
      />,
    );
    expect(screen.getByTestId("kb-retrieval-gate")).toHaveTextContent("前置未就绪");
    const dense = screen.getByRole("option", { name: /dense/ }) as HTMLOptionElement;
    const hybrid = screen.getByRole("option", { name: /hybrid/ }) as HTMLOptionElement;
    expect(dense.disabled).toBe(true);
    expect(hybrid.disabled).toBe(true);
  });
});
