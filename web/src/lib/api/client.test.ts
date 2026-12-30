import { afterEach, describe, expect, it, vi } from "vitest";
import {
  ApiError,
  UNAUTHORIZED_EVENT,
  apiErrorMessage,
  apiFetch,
  errorIntent,
  newTraceId,
  readCsrfToken,
  resetUnauthorizedLatch,
} from "./client";

function jsonResponse(status: number, body: unknown, headers?: Record<string, string>) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json", ...headers },
  });
}

afterEach(() => {
  vi.unstubAllGlobals();
  resetUnauthorizedLatch();
  document.cookie = "poly_csrf=; Max-Age=0; path=/";
});

describe("apiFetch", () => {
  it("sends credentials, JSON headers and a trace id", async () => {
    const fetchMock = vi.fn(
      async (input: RequestInfo | URL, init?: RequestInit) => {
        void input;
        void init;
        return jsonResponse(200, { ok: true });
      },
    );
    vi.stubGlobal("fetch", fetchMock);

    await apiFetch("/health");

    const [calledUrl, init] = fetchMock.mock.calls[0]!;
    expect(calledUrl).toBe("/api/v1/health");
    expect(init?.credentials).toBe("include");
    const headers = init?.headers as Record<string, string>;
    expect(headers["Content-Type"]).toBe("application/json");
    expect(headers["X-Trace-Id"]).toMatch(/^tr_fe_[0-9a-f]{16}$/);
    expect(headers["Accept-Language"]).toBe("zh-CN");
    expect(headers["X-CSRF-Token"]).toBeUndefined();
  });

  it("echoes the double-submit CSRF cookie on unsafe methods", async () => {
    document.cookie = "poly_csrf=csrf-token-123; path=/";
    expect(readCsrfToken()).toBe("csrf-token-123");
    const fetchMock = vi.fn(
      async (input: RequestInfo | URL, init?: RequestInit) => {
        void input;
        void init;
        return jsonResponse(200, { ok: true });
      },
    );
    vi.stubGlobal("fetch", fetchMock);

    await apiFetch("/threads", { method: "POST", body: "{}" });

    const [, init] = fetchMock.mock.calls[0]!;
    const headers = init?.headers as Record<string, string>;
    expect(headers["X-CSRF-Token"]).toBe("csrf-token-123");
  });

  it("maps the error envelope into ApiError (code + traceId)", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(() =>
        Promise.resolve(
          jsonResponse(409, {
            error: { code: "ATTENTION_ALREADY_RESOLVED", message: "已处理",
                     traceId: "tr_server_1" },
          }),
        ),
      ),
    );

    const error = (await apiFetch("/attentions/x/answer", { method: "POST" }).catch(
      (e: unknown) => e as ApiError,
    )) as ApiError;
    expect(error).toBeInstanceOf(ApiError);
    expect(error.status).toBe(409);
    expect(error.code).toBe("ATTENTION_ALREADY_RESOLVED");
    expect(error.traceId).toBe("tr_server_1");
  });

  it("falls back to INTERNAL_ERROR when the body has no envelope", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(() => Promise.resolve(jsonResponse(503, { weird: true }))),
    );
    const error = (await apiFetch("/x").catch((e: unknown) => e as ApiError)) as ApiError;
    expect(error.code).toBe("INTERNAL_ERROR");
    expect(error.status).toBe(503);
  });

  it("fires poly:unauthorized exactly once per episode", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(() =>
        Promise.resolve(jsonResponse(401, { error: { code: "UNAUTHORIZED" } })),
      ),
    );
    const listener = vi.fn();
    window.addEventListener(UNAUTHORIZED_EVENT, listener);

    await apiFetch("/threads").catch(() => undefined);
    await apiFetch("/tickets").catch(() => undefined);

    expect(listener).toHaveBeenCalledTimes(1);

    resetUnauthorizedLatch(); // login success re-arms the latch
    await apiFetch("/usage/summary").catch(() => undefined);
    expect(listener).toHaveBeenCalledTimes(2);
  });

  it("skipUnauthorized keeps the session alive (login wrong password)", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(() =>
        Promise.resolve(jsonResponse(401, { error: { code: "AUTH_FAILED" } })),
      ),
    );
    const listener = vi.fn();
    window.addEventListener(UNAUTHORIZED_EVENT, listener);

    await apiFetch("/auth/login", { method: "POST", skipUnauthorized: true }).catch(
      () => undefined,
    );
    expect(listener).not.toHaveBeenCalled();
  });

  it("single-flights concurrent 401 refreshes and retries both requests", async () => {
    let refreshCalls = 0;
    const attempts: Record<string, number> = {};
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/auth/refresh")) {
        refreshCalls += 1;
        await new Promise((resolve) => setTimeout(resolve, 20));
        return jsonResponse(200, { expiresIn: 3600 });
      }
      const path = url.replace("/api/v1", "");
      attempts[path] = (attempts[path] ?? 0) + 1;
      return attempts[path] === 1
        ? jsonResponse(401, { error: { code: "UNAUTHORIZED" } })
        : jsonResponse(200, { ok: true, path });
    });
    vi.stubGlobal("fetch", fetchMock);

    const [threads, tickets] = await Promise.all([
      apiFetch<{ ok: boolean; path: string }>("/threads"),
      apiFetch<{ ok: boolean; path: string }>("/tickets"),
    ]);

    expect(refreshCalls).toBe(1);
    expect(threads.path).toBe("/threads");
    expect(tickets.path).toBe("/tickets");
    expect(attempts["/threads"]).toBe(2);
    expect(attempts["/tickets"]).toBe(2);
  });

  it("does not try to refresh a failed login", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/auth/refresh")) {
        throw new Error("login must not call refresh");
      }
      return jsonResponse(401, { error: { code: "AUTH_FAILED" } });
    });
    vi.stubGlobal("fetch", fetchMock);
    const error = await apiFetch("/auth/login", {
      method: "POST", skipUnauthorized: true, body: "{}",
    }).catch((e: unknown) => e as ApiError);
    expect((error as ApiError).status).toBe(401);
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });
});

describe("errorIntent mapping (docs/49 §7.3)", () => {
  const cases: Array<[number, string, string]> = [
    [401, "AUTH_FAILED", "login"],
    [403, "FORBIDDEN", "forbidden"],
    [404, "NOT_FOUND", "not-found"],
    [409, "CONFLICT", "conflict"],
    [422, "VALIDATION_FAILED", "validation"],
    [400, "VALIDATION_FAILED", "validation"],
    [429, "RATE_LIMITED", "rate-limit"],
    [500, "INTERNAL_ERROR", "server"],
  ];
  it.each(cases)("%s %s -> %s", (status, code, intent) => {
    expect(errorIntent(new ApiError(status, code, ""))).toBe(intent);
  });
});

describe("apiErrorMessage", () => {
  it("keeps server messages and appends structured validation reasons", () => {
    expect(apiErrorMessage(new ApiError(
      400, "VALIDATION_FAILED", "Validation failed", undefined, {
        reason: "targetDatabaseUrl",
      },
    ))).toBe("Validation failed: targetDatabaseUrl");
  });

  it("uses code and reason when the server sent only a bare code", () => {
    expect(apiErrorMessage(new ApiError(
      409, "CONFLICT", "CONFLICT", undefined, {
        reason: "direction_unavailable",
      },
    ))).toBe("CONFLICT: direction_unavailable");
  });

  it("adds trace ids to server failures and falls back for unknown errors", () => {
    expect(apiErrorMessage(new ApiError(
      500, "INTERNAL_ERROR", "boom", "tr_123",
    ))).toBe("boom [tr_123]");
    expect(apiErrorMessage("oops", "fallback")).toBe("fallback");
  });
});

describe("newTraceId", () => {
  it("is unique and prefixed", () => {
    const a = newTraceId();
    const b = newTraceId();
    expect(a).not.toBe(b);
    expect(a.startsWith("tr_fe_")).toBe(true);
  });
});
