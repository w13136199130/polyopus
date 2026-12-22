import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { afterEach, describe, expect, it, vi } from "vitest";
import { callOpenApi, resolveOpenApiPath, routeMetadata } from "./operation";

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("generated OpenAPI operation caller", () => {
  it("derives method and /api/v1-relative path from generated route keys", () => {
    expect(routeMetadata("GET /api/v1/threads/{thread_id}/messages")).toEqual([
      "GET",
      "/threads/{thread_id}/messages",
    ]);
    expect(routeMetadata("POST /api/v1/auth/login")).toEqual([
      "POST",
      "/auth/login",
    ]);
    expect(resolveOpenApiPath(
      "GET /api/v1/threads/{thread_id}/messages",
      { thread_id: "th a/b" },
    )).toBe("/threads/th%20a%2Fb/messages");
    expect(() => resolveOpenApiPath(
      "GET /api/v1/threads/{thread_id}/messages",
      {},
    )).toThrow(/missing path parameter/);
  });

  it("sends path, query and JSON body from generated operation metadata", async () => {
    const fetchMock = vi.fn(async () => new Response(
      JSON.stringify({ items: [] }),
      { status: 200, headers: { "Content-Type": "application/json" } },
    ));
    vi.stubGlobal("fetch", fetchMock);

    await callOpenApi("POST /api/v1/auth/login", {
      body: { username: "admin", password: "pw" },
    });
    await callOpenApi("GET /api/v1/agents", {
      query: { status: "draft", q: "support", limit: undefined },
    });
    await callOpenApi("GET /api/v1/threads/{thread_id}/messages", {
      path: { thread_id: "th 1" },
    });

    const [loginUrl, loginInit] = fetchMock.mock.calls[0] as unknown as [
      string, RequestInit,
    ];
    expect(loginUrl).toBe("/api/v1/auth/login");
    expect(loginInit.method).toBe("POST");
    expect(JSON.parse(String(loginInit.body))).toEqual({
      username: "admin", password: "pw",
    });
    expect((loginInit.headers as Record<string, string>)["Content-Type"])
      .toBe("application/json");

    const [agentsUrl, agentsInit] = fetchMock.mock.calls[1] as unknown as [
      string, RequestInit,
    ];
    expect(agentsUrl).toBe("/api/v1/agents?status=draft&q=support");
    expect(agentsInit.method).toBe("GET");
    expect(agentsInit.body).toBeUndefined();

    const [messagesUrl] = fetchMock.mock.calls[2] as unknown as [
      string, RequestInit,
    ];
    expect(messagesUrl).toBe("/api/v1/threads/th%201/messages");
  });

  it("uploads FormData without forcing JSON content type", async () => {
    const fetchMock = vi.fn(async () => new Response(
      JSON.stringify({ id: "at_1", name: "a.txt", mime: "text/plain", size: 1, createdAt: 1 }),
      { status: 200, headers: { "Content-Type": "application/json" } },
    ));
    vi.stubGlobal("fetch", fetchMock);
    const form = new FormData();
    form.append("threadId", "t1");
    await callOpenApi("POST /api/v1/attachments", { form });
    const [url, init] = fetchMock.mock.calls[0] as unknown as [
      string, RequestInit,
    ];
    expect(url).toBe("/api/v1/attachments");
    expect(init.body).toBe(form);
    expect(
      (init.headers as Record<string, string>)["Content-Type"],
    ).not.toBe("application/json");
  });
});

describe("target domains use generated contract types", () => {
  it("wire.ts no longer hand-declares target-domain interfaces", () => {
    const wire = readFileSync(
      resolve(process.cwd(), "src/lib/api/wire.ts"), "utf-8",
    );
    const moved = [
      "LoginRequest", "SessionUser", "LoginResponse", "Thread", "ThreadSettings",
      "Message", "MessageListResponse", "PostTurnResponse", "AttachmentInfo",
      "SteerItem", "AgentRow", "AgentListResponse", "AgentTemplate",
      "AgentEffective", "AgentExplain", "AgentBundle", "AgentFile",
      "AgentVersion", "SubagentRow", "SubagentCatalog", "KnowledgeBaseRow",
      "KnowledgeDocRow", "KnowledgeSearchResult",
      "KnowledgeRetrievalCapabilities", "ConnectorCatalogRow",
      "ConnectorInstanceRow", "ConnectorToolRow",
    ];
    for (const name of moved) {
      expect(
        new RegExp(`export (interface|type) ${name}\\b`).test(wire),
        `${name} should come from openapi.gen.ts`,
      ).toBe(false);
    }
    expect(wire).toContain('from "./openapi.gen"');
  });

  it("generated types include target request and response contracts", () => {
    const generated = readFileSync(
      resolve(process.cwd(), "src/lib/api/openapi.gen.ts"), "utf-8",
    );
    for (const declaration of [
      "export interface SessionUser",
      "export interface Thread",
      "export interface AgentRow",
      "export interface KnowledgeBaseRow",
      "export interface ConnectorInstanceRow",
      "export interface LoginBody",
      "export interface CreateThreadBody",
      "export interface AgentCreateBody",
      "export interface KbCreateBody",
      "export interface InstanceCreateBody",
      "export type OpenApiResponse",
      "export type OpenApiRequestBody",
    ]) {
      expect(generated).toContain(declaration);
    }
    expect(generated).toContain("response: ThreadListResponse;");
    expect(generated).toContain("response: AgentListResponse;");
    expect(generated).toContain("response: KnowledgeSearchResult;");
    expect(generated).toContain("response: ConnectorInstanceRow;");
  });
});
