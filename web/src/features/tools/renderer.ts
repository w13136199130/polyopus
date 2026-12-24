/**
 * FE-2: versioned tool UI renderer SDK.
 *
 * A tool result may carry `ui: { api_version, renderer, version?, props }`.
 * Host-side rules:
 * - api_version must match TOOL_RENDERER_API_VERSION (major compatibility).
 * - unknown/invalid renderers fall back to the default tool card.
 * - renderer modules are loaded as blob ES modules, bounded in size, and
 *   mounted through the host contract (patchResult/openPanel/openArtifact/
 *   request/i18n/locale).
 */
import { apiFetch } from "@/lib/api/client";
import {
  MESSAGES,
  getLocale,
  t,
  type MessageKey,
} from "@/lib/i18n";

export const TOOL_RENDERER_API_VERSION = 1;
export const MAX_RENDERER_PROPS_BYTES = 64 * 1024;
export const MAX_RENDERER_SOURCE_BYTES = 256 * 1024;

const RENDERER_ID = /^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$/;

export interface ToolUiSpec {
  apiVersion: 1;
  renderer: string;
  version?: number;
  props: Record<string, unknown>;
}

export interface ToolRendererHost {
  callId: string;
  toolName: string;
  props: Record<string, unknown>;
  locale: string;
  /** Patch the result of one call without re-running the model. */
  patchResult(callId: string, data: unknown): void;
  /** Ask the host to open a side panel (workspace/trace/artifact/...). */
  openPanel(kind: string, props?: Record<string, unknown>): void;
  /** Convenience alias for opening a produced artifact. */
  openArtifact(artifactId: string, props?: Record<string, unknown>): void;
  /** Same-origin API request helper (path relative to /api/v1). */
  request<T = unknown>(path: string, init?: RequestInit): Promise<T>;
  /** Host shell translations; unknown keys return the key unchanged. */
  i18n(key: string, params?: Record<string, string | number>): string;
}

export interface ToolRendererInstance {
  update?(props: Record<string, unknown>): void;
  unmount?(): void;
}

export interface ToolRendererModule {
  api_version: number;
  mount(
    el: HTMLElement,
    host: ToolRendererHost,
  ): void | ToolRendererInstance;
}

function isObject(value: unknown): value is Record<string, unknown> {
  return Boolean(value) && typeof value === "object" && !Array.isArray(value);
}

/** Normalize a raw tool result into the host's canonical UI descriptor. */
export function parseToolUi(output: unknown): ToolUiSpec | null {
  let value = output;
  if (typeof value === "string") {
    try {
      value = JSON.parse(value) as unknown;
    } catch {
      return null;
    }
  }
  if (!isObject(value) || !isObject(value.ui)) return null;
  const raw = value.ui;
  const apiRaw = raw.api_version ?? raw.apiVersion
    ?? (raw.api_version === undefined ? raw.version : undefined);
  if (apiRaw !== TOOL_RENDERER_API_VERSION) return null;
  if (typeof raw.renderer !== "string" || !RENDERER_ID.test(raw.renderer)) {
    return null;
  }
  const props = raw.props ?? {};
  if (!isObject(props)) return null;
  let bytes: number;
  try {
    bytes = new TextEncoder().encode(JSON.stringify(props)).length;
  } catch {
    return null;
  }
  if (bytes > MAX_RENDERER_PROPS_BYTES) return null;
  const spec: ToolUiSpec = {
    apiVersion: TOOL_RENDERER_API_VERSION,
    renderer: raw.renderer,
    props,
  };
  if (
    (raw.api_version !== undefined || raw.apiVersion !== undefined)
    && typeof raw.version === "number"
    && Number.isInteger(raw.version)
    && raw.version >= 0
  ) {
    spec.version = raw.version;
  }
  return spec;
}

export function assertToolRendererModule(value: unknown): ToolRendererModule {
  const candidate = isObject(value) && "default" in value ? value.default : value;
  if (!isObject(candidate)) {
    throw new Error("TOOL_RENDERER_CONTRACT_INVALID");
  }
  if (candidate.api_version !== TOOL_RENDERER_API_VERSION) {
    throw new Error("TOOL_RENDERER_API_VERSION_UNSUPPORTED");
  }
  if (typeof candidate.mount !== "function") {
    throw new Error("TOOL_RENDERER_CONTRACT_INVALID");
  }
  return candidate as unknown as ToolRendererModule;
}

const renderers = new Map<string, ToolRendererModule>();

export function registerToolRenderer(
  id: string,
  module: ToolRendererModule,
): void {
  if (!RENDERER_ID.test(id)) {
    throw new Error("TOOL_RENDERER_ID_INVALID");
  }
  renderers.set(id, assertToolRendererModule(module));
}

export function unregisterToolRenderer(id: string): boolean {
  return renderers.delete(id);
}

export function getToolRenderer(id: string): ToolRendererModule | undefined {
  return renderers.get(id);
}

export function listToolRenderers(): string[] {
  return [...renderers.keys()].sort();
}

/** Test/boot helper: clear process-local registrations. */
export function clearToolRenderers(): void {
  renderers.clear();
}

export interface LoadToolRendererOptions {
  importer?: (url: string) => Promise<unknown>;
  createObjectURL?: (blob: Blob) => string;
  revokeObjectURL?: (url: string) => void;
  maxBytes?: number;
}

/**
 * Load a renderer ES module from source via a temporary blob URL.
 * The URL is always revoked; oversized or contract-invalid modules reject.
 */
export async function loadToolRendererModule(
  source: string,
  options: LoadToolRendererOptions = {},
): Promise<ToolRendererModule> {
  if (typeof source !== "string" || !source.trim()) {
    throw new Error("TOOL_RENDERER_SOURCE_EMPTY");
  }
  const bytes = new TextEncoder().encode(source).length;
  if (bytes > (options.maxBytes ?? MAX_RENDERER_SOURCE_BYTES)) {
    throw new Error("TOOL_RENDERER_SOURCE_TOO_LARGE");
  }
  const createUrl = options.createObjectURL
    ?? (typeof URL !== "undefined" && typeof URL.createObjectURL === "function"
      ? URL.createObjectURL.bind(URL)
      : null);
  const revokeUrl = options.revokeObjectURL
    ?? (typeof URL !== "undefined" && typeof URL.revokeObjectURL === "function"
      ? URL.revokeObjectURL.bind(URL)
      : null);
  if (!createUrl) throw new Error("TOOL_RENDERER_BLOB_UNSUPPORTED");
  const url = createUrl(new Blob([source], { type: "text/javascript" }));
  try {
    const importer = options.importer
      ?? ((target: string) => import(/* @vite-ignore */ target));
    return assertToolRendererModule(await importer(url));
  } finally {
    revokeUrl?.(url);
  }
}

export async function registerToolRendererFromSource(
  id: string,
  source: string,
  options: LoadToolRendererOptions = {},
): Promise<ToolRendererModule> {
  const module = await loadToolRendererModule(source, options);
  registerToolRenderer(id, module);
  return module;
}

export function hostI18n(
  key: string,
  params?: Record<string, string | number>,
): string {
  if (!(key in MESSAGES["en-US"])) return key;
  return t(key as MessageKey, getLocale(), params);
}

export interface CreateHostOptions {
  callId: string;
  toolName: string;
  props: Record<string, unknown>;
  patchResult: (callId: string, data: unknown) => void;
  openPanel?: (kind: string, props?: Record<string, unknown>) => void;
}

export function createToolRendererHost(options: CreateHostOptions): ToolRendererHost {
  const openPanel = (kind: string, props?: Record<string, unknown>) => {
    options.openPanel?.(kind, props);
    if (typeof window !== "undefined") {
      window.dispatchEvent(new CustomEvent("poly:tool-open-panel", {
        detail: { kind, props: props ?? {}, callId: options.callId },
      }));
    }
  };
  return {
    callId: options.callId,
    toolName: options.toolName,
    props: options.props,
    get locale() {
      return getLocale();
    },
    patchResult: options.patchResult,
    openPanel,
    openArtifact: (artifactId, props) =>
      openPanel("artifact", { artifactId, ...(props ?? {}) }),
    request: <T = unknown>(path: string, init?: RequestInit) =>
      apiFetch<T>(path, init),
    i18n: hostI18n,
  };
}
