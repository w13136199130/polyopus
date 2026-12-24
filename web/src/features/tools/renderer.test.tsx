import { act, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ToolResultRenderer } from "./ToolResultRenderer";
import {
  MAX_RENDERER_PROPS_BYTES,
  MAX_RENDERER_SOURCE_BYTES,
  assertToolRendererModule,
  clearToolRenderers,
  createToolRendererHost,
  getToolRenderer,
  hostI18n,
  loadToolRendererModule,
  parseToolUi,
  registerToolRenderer,
  registerToolRendererFromSource,
  unregisterToolRenderer,
  type ToolRendererHost,
  type ToolRendererModule,
} from "./renderer";

afterEach(() => {
  clearToolRenderers();
  vi.restoreAllMocks();
});

describe("tool renderer contract parsing (FE-2)", () => {
  it("parses canonical and legacy api_version descriptors", () => {
    expect(parseToolUi({
      ui: { api_version: 1, renderer: "weather.card", props: { city: "北京" } },
    })).toEqual({
      apiVersion: 1,
      renderer: "weather.card",
      props: { city: "北京" },
    });
    expect(parseToolUi({
      ui: { renderer: "weather.card", version: 1, props: {} },
    })).toEqual({
      apiVersion: 1,
      renderer: "weather.card",
      props: {},
    });
    expect(parseToolUi(JSON.stringify({
      ui: { api_version: 1, renderer: "a.b", version: 2, props: { x: 1 } },
    }))).toEqual({
      apiVersion: 1,
      renderer: "a.b",
      version: 2,
      props: { x: 1 },
    });
  });

  it("rejects unsupported versions, invalid ids, bad props and huge payloads", () => {
    expect(parseToolUi({ ui: { api_version: 2, renderer: "a.b", props: {} } })).toBeNull();
    expect(parseToolUi({ ui: { api_version: 1, renderer: "bad id", props: {} } })).toBeNull();
    expect(parseToolUi({ ui: { api_version: 1, renderer: "a.b", props: [] } })).toBeNull();
    expect(parseToolUi({
      ui: {
        api_version: 1,
        renderer: "a.b",
        props: { x: "y".repeat(MAX_RENDERER_PROPS_BYTES + 1) },
      },
    })).toBeNull();
    expect(parseToolUi("not-json")).toBeNull();
    expect(parseToolUi({ ui: null })).toBeNull();
  });
});

describe("renderer registry and blob-ESM loader", () => {
  const fakeModule: ToolRendererModule = {
    api_version: 1,
    mount: vi.fn(),
  };

  it("registers only compatible modules and removes them cleanly", () => {
    registerToolRenderer("weather.card", fakeModule);
    expect(getToolRenderer("weather.card")).toBe(fakeModule);
    expect(unregisterToolRenderer("weather.card")).toBe(true);
    expect(getToolRenderer("weather.card")).toBeUndefined();
    expect(() => registerToolRenderer("bad id", fakeModule))
      .toThrow("TOOL_RENDERER_ID_INVALID");
    expect(() => assertToolRendererModule({ api_version: 2, mount: () => undefined }))
      .toThrow("TOOL_RENDERER_API_VERSION_UNSUPPORTED");
    expect(() => assertToolRendererModule({ api_version: 1 }))
      .toThrow("TOOL_RENDERER_CONTRACT_INVALID");
  });

  it("loads a bounded source through a revoked blob URL", async () => {
    const importer = vi.fn(async () => ({ default: fakeModule }));
    const createObjectURL = vi.fn(() => "blob:renderer-1");
    const revokeObjectURL = vi.fn();
    const loaded = await loadToolRendererModule("export default {}", {
      importer, createObjectURL, revokeObjectURL,
    });
    expect(loaded).toBe(fakeModule);
    expect(createObjectURL).toHaveBeenCalledTimes(1);
    expect(importer).toHaveBeenCalledWith("blob:renderer-1");
    expect(revokeObjectURL).toHaveBeenCalledWith("blob:renderer-1");
  });

  it("rejects empty, oversized and contract-invalid blob modules while still revoking", async () => {
    await expect(loadToolRendererModule("")).rejects.toThrow("TOOL_RENDERER_SOURCE_EMPTY");
    await expect(loadToolRendererModule("x".repeat(MAX_RENDERER_SOURCE_BYTES + 1)))
      .rejects.toThrow("TOOL_RENDERER_SOURCE_TOO_LARGE");
    const revoke = vi.fn();
    await expect(loadToolRendererModule("export default {}", {
      importer: async () => ({ default: { api_version: 1 } }),
      createObjectURL: () => "blob:bad",
      revokeObjectURL: revoke,
    })).rejects.toThrow("TOOL_RENDERER_CONTRACT_INVALID");
    expect(revoke).toHaveBeenCalledWith("blob:bad");
  });

  it("registers a loaded module by id", async () => {
    await registerToolRendererFromSource("x.card", "export default {}", {
      importer: async () => fakeModule,
      createObjectURL: () => "blob:x",
      revokeObjectURL: vi.fn(),
    });
    expect(getToolRenderer("x.card")).toBe(fakeModule);
  });

  it("exposes host helpers (panel event, i18n, request)", async () => {
    const opened = vi.fn();
    const listener = vi.fn();
    window.addEventListener("poly:tool-open-panel", listener);
    const host = createToolRendererHost({
      callId: "tc_1",
      toolName: "weather",
      props: { city: "北京" },
      patchResult: vi.fn(),
      openPanel: opened,
    });
    host.openArtifact("art_1", { title: "报告" });
    expect(opened).toHaveBeenCalledWith("artifact", {
      artifactId: "art_1", title: "报告",
    });
    expect(listener).toHaveBeenCalled();
    window.removeEventListener("poly:tool-open-panel", listener);
    expect(host.i18n("nav.chat")).toBe(hostI18n("nav.chat"));
    expect(host.i18n("plugin.custom.key")).toBe("plugin.custom.key");
    await expect(host.request("/missing", { method: "GET" })).rejects.toBeTruthy();
  });
});

describe("ToolResultRenderer mount, patch and fallback", () => {
  it("mounts a registered renderer, forwards patchResult/update and unmounts", async () => {
    let capturedHost: ToolRendererHost | null = null;
    const unmount = vi.fn();
    const update = vi.fn();
    registerToolRenderer("weather.card", {
      api_version: 1,
      mount(el, host) {
        capturedHost = host;
        el.textContent = String(host.props.city);
        return { update, unmount };
      },
    });
    const onPatch = vi.fn();
    const { unmount: remove } = render(
      <ToolResultRenderer
        spec={{
          apiVersion: 1,
          renderer: "weather.card",
          props: { city: "北京" },
        }}
        callId="tc_1"
        toolName="weather"
        fallback={<div>默认卡片</div>}
        onPatch={onPatch}
      />,
    );
    expect(screen.getByTestId("tool-renderer").textContent).toBe("北京");
    expect(capturedHost).not.toBeNull();
    act(() => {
      capturedHost!.patchResult("tc_1", { city: "上海" });
    });
    expect(onPatch).toHaveBeenCalledWith("tc_1", { city: "上海" });
    await waitFor(() => expect(update).toHaveBeenCalled());
    expect(capturedHost!.props.city).toBe("上海");
    remove();
    expect(unmount).toHaveBeenCalled();
  });

  it("falls back on unknown renderer and on mount failure", () => {
    const unknown = render(
      <ToolResultRenderer
        spec={{ apiVersion: 1, renderer: "unknown.card", props: {} }}
        callId="tc_2"
        toolName="weather"
        fallback={<div>默认卡片</div>}
      />,
    );
    expect(unknown.getByText("默认卡片")).toBeInTheDocument();

    vi.spyOn(console, "error").mockImplementation(() => undefined);
    registerToolRenderer("broken.card", {
      api_version: 1,
      mount() {
        throw new Error("boom");
      },
    });
    render(
      <ToolResultRenderer
        spec={{ apiVersion: 1, renderer: "broken.card", props: {} }}
        callId="tc_3"
        toolName="weather"
        fallback={<div>回落卡片</div>}
      />,
    );
    expect(screen.getByText("回落卡片")).toBeInTheDocument();
  });
});
