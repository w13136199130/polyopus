import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { afterEach, describe, expect, it, vi } from "vitest";
import { OPENAPI_ROUTES } from "../openapi.gen";
import { ENDPOINT_GROUPS, groups } from "./index";

// cwd is web/ under `pnpm --dir web test`
const IMPLEMENTED = JSON.parse(
  readFileSync(resolve(process.cwd(), "../schemas/api/implemented.json"), "utf-8"),
) as { count: number; ops: Array<{ method: string; path: string }> };

describe("endpoint whitelist (P0-2: contract types != implementation)", () => {
  it("generated OpenAPI route metadata matches implemented.json", () => {
    const generated = Object.keys(OPENAPI_ROUTES).sort();
    const implemented = IMPLEMENTED.ops
      .map((op) => `${op.method} ${op.path}`)
      .sort();
    expect(generated).toEqual(implemented);
  });

  it("every wrapper route is implemented by the backend", () => {
    const implemented = new Set(
      IMPLEMENTED.ops.map((op) => `${op.method} ${op.path}`),
    );
    expect(implemented.size).toBeGreaterThan(0);

    const routed: Array<[string, string]> = [];
    for (const group of ENDPOINT_GROUPS) {
      for (const wrapper of Object.values(group)) {
        routed.push(wrapper.route);
      }
    }
    // 320 typed wrappers; admin/audit, backup, outbox and webhook ops are
    // intentionally not wrapped by the client.
    expect(routed.length).toBe(320);

    for (const [method, path] of routed) {
      const full = path.startsWith("/api/") || path === "/healthz"
        ? path
        : `/api/v1${path}`;
      expect(
        implemented.has(`${method} ${full}`),
        `${method} ${full} is not in schemas/api/implemented.json — the backend does not serve it`,
      ).toBe(true);
    }
  });
});


describe("endpoint fetch contract", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("groups.setMembers sends POST with JSON body to the declared route", async () => {
    const fetchMock = vi.fn(async () => new Response(
      JSON.stringify({ groupId: "g_1", name: "g", memberCount: 1 }),
      { status: 200, headers: { "Content-Type": "application/json" } },
    ));
    vi.stubGlobal("fetch", fetchMock);
    await groups.setMembers("g_1", ["u_1"]);
    const [url, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe("/api/v1/groups/g_1/members");
    expect(init.method).toBe("POST");
    expect(JSON.parse(String(init.body))).toEqual({ userIds: ["u_1"] });
  });
});
