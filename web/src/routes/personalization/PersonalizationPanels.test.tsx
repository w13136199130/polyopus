import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { describe, expect, it, vi } from "vitest";
import type { AgentRow } from "@/lib/api/wire";
import { PluginsPanel } from "./PersonalizationPanels";

vi.mock("@/features/plugins/api", () => ({
  PLUGIN_RUNTIME_AVAILABLE: false,
  usePlugins: () => ({
    data: {
      items: [{
        pluginId: "example.echo",
        name: "Echo",
        version: "1.0.0",
        status: "enabled",
        permissions: ["tools:read"],
        tools: ["plugin.echo"],
        signed: true,
      }],
    },
    isLoading: false,
    isError: false,
  }),
  useTogglePlugin: () => ({ mutate: vi.fn(), isPending: false }),
}));

vi.mock("@/lib/auth/permissions", () => ({ useCan: () => true }));

const agent: AgentRow = {
  id: "ag_1",
  agentId: "ag_1",
  name: "测试专家",
  description: null,
  status: "published",
  version: 1,
  model: "fake",
  tools: [],
  systemPrompt: "",
  createdAt: 0,
  updatedAt: 0,
};

describe("PluginsPanel (CAP-07 stopgap)", () => {
  it("does not offer a per-expert switch while the runtime is missing", () => {
    render(
      <MemoryRouter>
        <PluginsPanel agent={agent} />
      </MemoryRouter>,
    );
    expect(screen.getByTestId("plugin-runtime-notice")).toBeInTheDocument();
    expect(screen.queryByTestId("personalization-plugin-toggle")).toBeNull();
    expect(screen.getAllByText("运行时未开放").length).toBeGreaterThan(0);
    expect(screen.getByText("已登记")).toBeInTheDocument();
  });
});
