import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router";
import { describe, expect, it, vi } from "vitest";
import type { PluginRow } from "@/lib/api/wire";
import { AdminPluginsTab } from "./AdminPluginsTab";

const plugin = {
  pluginId: "zip-demo",
  name: "ZIP 隔离插件",
  version: "1.0.0",
  apiVersion: "2.0",
  status: "ready",
  permissions: ["tools:call"],
  tools: ["plugin.zip-demo.echo"],
  toolDetails: [],
  source: "zip",
  signed: true,
  signatureVerified: true,
  signer: "local",
  trustState: "verified",
  runtimeReady: true,
  runtimeTransport: "stdio",
  sandboxMode: "process",
  sandboxRequestedMode: "auto",
  isolationLevel: "process",
  osSandboxed: false,
  installedAt: 1,
} as PluginRow;

const query = {
  data: { items: [plugin] },
  isLoading: false,
  isError: false,
  error: null,
  refetch: vi.fn(),
};
const mutation = {
  mutate: vi.fn(),
  mutateAsync: vi.fn(),
  isPending: false,
};

vi.mock("@/features/plugins/api", () => ({
  usePlugins: () => query,
  usePluginMarket: () => ({
    data: { items: [], categories: ["全部"] },
    isLoading: false, isError: false, error: null, refetch: vi.fn(),
  }),
  useTogglePlugin: () => mutation,
  useUninstallPlugin: () => mutation,
  useInstallMarketPlugin: () => mutation,
  useInstallZipPlugin: () => mutation,
  useReloadPlugins: () => mutation,
}));

vi.mock("@/lib/auth/permissions", () => ({
  useCan: () => true,
}));

describe("AdminPluginsTab", () => {
  it("shows the real sandbox mode and isolation level from the backend", async () => {
    const user = userEvent.setup();
    render(
      <MemoryRouter>
        <AdminPluginsTab onNotice={() => {}} onError={() => {}} />
      </MemoryRouter>,
    );
    await user.click(screen.getByTestId("admin-plugin-detail"));
    const sandbox = await screen.findByTestId("admin-plugin-sandbox");
    expect(sandbox).toHaveTextContent("process 隔离");
    expect(sandbox).toHaveTextContent("sandboxMode=process");
    expect(sandbox).toHaveTextContent("受控进程隔离");
    expect(sandbox).not.toHaveTextContent("OS 级沙箱已启用");
  });
});
