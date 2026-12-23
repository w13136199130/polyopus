import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import type { ModelServiceRow } from "@/lib/api/wire";

vi.mock("@/features/admin/api", () => ({
  useUpdateModelService: () => ({ mutate: vi.fn() }),
}));

import { ServiceCard } from "./AdminModelFamilyPanels";

function service(overrides: Partial<ModelServiceRow> = {}): ModelServiceRow {
  return {
    serviceId: "ms_search_deepseek",
    family: "search",
    providerKey: "deepseek",
    name: "DeepSeek Search",
    kind: "openai_compat",
    description: "搜索",
    baseUrl: "https://api.deepseek.com/v1",
    configured: false,
    hasKey: false,
    status: "unsupported",
    enabled: false,
    builtin: false,
    requiresKey: true,
    isCustom: false,
    supported: false,
    unsupportedReason: "暂未实现 DeepSeek 搜索协议适配",
    capabilities: [],
    models: [],
    note: "",
    config: {},
    isDefault: false,
    updatedAt: null,
    ...overrides,
  };
}

describe("ServiceCard unsupported presets", () => {
  it("shows the unsupported badge/reason and hides actions", () => {
    const onConfigure = vi.fn();
    render(
      <ServiceCard
        service={service()}
        canSetCurrent
        onConfigure={onConfigure}
        onSetCurrent={vi.fn()}
        onNotice={vi.fn()}
        onError={vi.fn()}
      />,
    );
    expect(screen.getByText("暂不支持")).toBeInTheDocument();
    expect(screen.getByTestId("model-service-unsupported-reason"))
      .toHaveTextContent("暂未实现 DeepSeek 搜索协议适配");
    expect(screen.queryByTestId("model-service-configure-deepseek"))
      .not.toBeInTheDocument();
    expect(screen.queryByTestId("model-service-current-deepseek"))
      .not.toBeInTheDocument();
  });
});
