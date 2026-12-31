import { describe, expect, it } from "vitest";
import type { ProviderModelRow } from "@/lib/api/wire";
import {
  emptyModelForm,
  modelCapsPayload,
  modelFormOf,
} from "./AdminChatModelsHelpers";

function row(caps: ProviderModelRow["caps"]): ProviderModelRow {
  return {
    modelId: "md_1",
    providerId: "pv_1",
    name: "deepseek-chat",
    displayName: null,
    enabled: true,
    isDefault: true,
    caps,
  };
}

describe("AdminChatModelsHelpers tool capability", () => {
  it("treats legacy empty caps as tools-enabled and persists the toggle", () => {
    const legacy = modelFormOf(row({}));
    expect(legacy.supports_tools).toBe(true);
    expect(modelCapsPayload(legacy).supports_tools).toBe(true);
    expect(emptyModelForm().supports_tools).toBe(true);

    const disabled = { ...legacy, supports_tools: false };
    expect(modelFormOf(row({ supports_tools: false })).supports_tools).toBe(false);
    expect(modelCapsPayload(disabled).supports_tools).toBe(false);
  });
});
