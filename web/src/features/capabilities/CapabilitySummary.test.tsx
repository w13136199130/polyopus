import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import type { AgentRow } from "@/lib/api/wire";
import { CapabilitySummary } from "./CapabilitySummary";

vi.mock("@/features/agents/api", () => {
  const effective = {
    agentId: "ag_1",
    versionId: "12",
    model: "deepseek-flash",
    promptHash: "x".repeat(64),
    skills: ["bi_summary01"],
    tools: ["fs.read", "fs.write"],
    connectors: [],
    knowledge: ["kb_1"],
    subagents: ["general-purpose"],
    channels: [],
    memory: { enabled: true, scope: "user" },
    provenance: {
      model: "session",
      skills: "expert",
      tools: "expert",
      subagents: "expert",
      knowledge: "session",
      connectors: "catalog",
      channels: "expert",
      memory: "expert",
    },
  };
  const explain = {
    agentId: "ag_1",
    versionId: "12",
    capability: "tools",
    item: null,
    enabled: false,
    source: "expert",
    reason: "expert_disabled",
    value: ["fs.read"],
    provenance: { tools: "expert" },
  };
  return {
    useAgentEffective: () => ({
      data: effective, isLoading: false, isError: false,
    }),
    useAgentExplain: () => ({
      data: explain, isLoading: false, isError: false,
    }),
  };
});

const agent: AgentRow = {
  id: "ag_1",
  agentId: "ag_1",
  name: "测试专家",
  description: null,
  status: "published",
  version: 3,
  model: "deepseek-flash",
  tools: [],
  systemPrompt: "",
  createdAt: 0,
  updatedAt: 0,
};

describe("CapabilitySummary", () => {
  it("shows every capability with its source and an override count", () => {
    render(<CapabilitySummary agent={agent} />);
    expect(screen.getByTestId("capability-summary")).toBeInTheDocument();
    expect(screen.getByTestId("capability-model")).toHaveTextContent("本会话");
    expect(screen.getByTestId("capability-tools")).toHaveAttribute("title", "工具：专家");
    expect(screen.getByTestId("capability-connectors")).toHaveTextContent("目录");
    expect(screen.getByText("2 项会话覆盖")).toBeInTheDocument();
  });

  it("opens the explain dialog for one capability", async () => {
    render(<CapabilitySummary agent={agent} />);
    await userEvent.click(screen.getByTestId("capability-tools"));
    expect(await screen.findByText("专家显式关闭")).toBeInTheDocument();
    expect(screen.getByTestId("capability-values")).toHaveTextContent("fs.read");
    expect(screen.getByText("v12")).toBeInTheDocument();
  });

  it("compact mode renders one button and a full list", async () => {
    render(<CapabilitySummary agent={agent} compact />);
    const button = screen.getByTestId("chat-capability-button");
    expect(button).toHaveTextContent("能力 · 2 覆盖");
    await userEvent.click(button);
    expect(await screen.findByText("本会话能力")).toBeInTheDocument();
    expect(screen.getByTestId("chat-capability-model")).toHaveTextContent("本会话");
  });

  it("renders nothing without an expert", () => {
    const { container } = render(<CapabilitySummary agent={null} />);
    expect(container).toBeEmptyDOMElement();
  });
});
