import { fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { describe, expect, it, vi } from "vitest";
import type { AgentRow } from "@/lib/api/wire";
import { PluginsPanel } from "./PersonalizationPanels";

const saveMutate = vi.fn();

vi.mock("@/features/plugins/api", () => ({
  usePlugins: () => ({
    data: {
      items: [{
        pluginId: "unit-convert",
        name: "单位换算",
        description: "换算数值单位",
        category: "工具",
        icon: "⇄",
        color: "#7c3aed",
        version: "0.1.0",
        status: "ready",
        permissions: ["tools:call"],
        tools: ["plugin.unit-convert.convert"],
        runtimeReady: true,
        signed: true,
      }],
    },
    isLoading: false,
    isError: false,
  }),
  useTogglePlugin: () => ({ mutate: vi.fn(), isPending: false }),
}));

vi.mock("@/features/tools/api", () => ({
  useAgentTools: () => ({
    data: {
      items: [
        { toolKey: "fs.read", enabled: true },
        { toolKey: "plugin.unit-convert.convert", enabled: false },
      ],
    },
    isLoading: false,
  }),
  useSetAgentTools: () => ({ mutate: saveMutate, isPending: false }),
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

describe("PluginsPanel (runtime plugin)", () => {
  it("offers a per-expert switch that updates the expert's tool bindings", () => {
    render(
      <MemoryRouter>
        <PluginsPanel agent={agent} />
      </MemoryRouter>,
    );
    expect(screen.queryByTestId("plugin-runtime-notice")).toBeNull();
    const toggle = screen.getByTestId("personalization-plugin-toggle");
    expect(toggle).not.toBeChecked();
    fireEvent.click(toggle);
    expect(saveMutate).toHaveBeenCalledTimes(1);
    const items = saveMutate.mock.calls[0][0] as Array<{
      toolKey: string;
      enabled: boolean;
    }>;
    expect(items).toContainEqual({
      toolKey: "plugin.unit-convert.convert",
      enabled: true,
    });
    expect(items).toContainEqual({ toolKey: "fs.read", enabled: true });
  });
});
