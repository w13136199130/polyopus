/**
 * API client (docs/49 §7): one fetch wrapper, cookie-first auth, trace ids,
 * error-envelope mapping and a single-flight global 401.
 *
 * Rules pinned by tests:
 * - credentials: "include"; token never read from storage
 * - every request carries X-Trace-Id; ApiError surfaces the server's traceId
 * - a 401 fires the `poly:unauthorized` event exactly ONCE per episode
 *   (login itself opts out via `skipUnauthorized`)
 */

import { getLocale } from "@/lib/i18n";

export const UNAUTHORIZED_EVENT = "poly:unauthorized";

export class ApiError extends Error {
  readonly status: number;
  readonly code: string;
  readonly traceId?: string;
  readonly details: Record<string, unknown>;

  constructor(
    status: number,
    code: string,
    message: string,
    traceId?: string,
    details: Record<string, unknown> = {},
  ) {
    super(message || code);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
    this.traceId = traceId;
    this.details = details;
  }
}

const BASE = "/api/v1";

interface Envelope {
  error?: {
    code?: string;
    message?: string;
    traceId?: string;
    details?: Record<string, unknown>;
  };
}

let unauthorizedInFlight = false;
let refreshInFlight: Promise<boolean> | null = null;

/** Test hook: reset the single-flight latch (also cleared on login success). */
export function resetUnauthorizedLatch(): void {
  unauthorizedInFlight = false;
  refreshInFlight = null;
}

/** Fire the global unauthorized event once per episode (also used by the SSE client on stream 401). */
export function fireUnauthorizedOnce(): void {
  if (unauthorizedInFlight) return;
  unauthorizedInFlight = true;
  window.dispatchEvent(new Event(UNAUTHORIZED_EVENT));
}

export function newTraceId(): string {
  const c = globalThis.crypto;
  if (c?.getRandomValues) {
    const bytes = new Uint8Array(8);
    c.getRandomValues(bytes);
    return `tr_fe_${Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("")}`;
  }
  // jsdom fallback
  return `tr_fe_${Math.random().toString(16).slice(2).padEnd(16, "0")}`;
}

export interface ApiFetchOptions extends RequestInit {
  /** 401 does not fire the global unauthorized event (login, boot probe). */
  skipUnauthorized?: boolean;
  /** Do not attempt the cookie refresh flow (login itself). */
  skipAuthRefresh?: boolean;
}

const UNSAFE_METHODS = new Set(["POST", "PUT", "PATCH", "DELETE"]);

/** Read the non-HttpOnly double-submit CSRF cookie set by login/refresh. */
export function readCsrfToken(): string {
  if (typeof document === "undefined") return "";
  const part = document.cookie
    .split(";")
    .map((item) => item.trim())
    .find((item) => item.startsWith("poly_csrf="));
  return part ? decodeURIComponent(part.slice("poly_csrf=".length)) : "";
}

/**
 * Single-flight cookie refresh. Concurrent 401s across API calls wait for the
 * same POST /auth/refresh; the server returns rotated HttpOnly cookies only.
 */
export function refreshAccessToken(): Promise<boolean> {
  if (refreshInFlight) return refreshInFlight;
  const csrf = readCsrfToken();
  refreshInFlight = (async () => {
    try {
      const response = await fetch(`${BASE}/auth/refresh`, {
        method: "POST",
        credentials: "include",
        headers: {
          "Content-Type": "application/json",
          "X-Trace-Id": newTraceId(),
          "Accept-Language": getLocale(),
          ...(csrf ? { "X-CSRF-Token": csrf } : {}),
        },
        body: "{}",
      });
      await response.text();
      return response.ok;
    } catch {
      return false;
    } finally {
      refreshInFlight = null;
    }
  })();
  return refreshInFlight;
}

const NO_REFRESH_PREFIXES = [
  "/auth/login",
  "/auth/logout",
  "/auth/refresh",
  "/auth/token",
];

export async function apiFetch<T>(
  path: string,
  options: ApiFetchOptions = {},
): Promise<T> {
  const { skipUnauthorized, skipAuthRefresh, headers, ...init } = options;
  const method = (init.method ?? "GET").toUpperCase();
  const isForm = typeof FormData !== "undefined" && init.body instanceof FormData;
  const send = () => {
    const csrf = UNSAFE_METHODS.has(method) ? readCsrfToken() : "";
    return fetch(`${BASE}${path}`, {
      ...init,
      credentials: "include",
      headers: {
        ...(isForm ? {} : { "Content-Type": "application/json" }),
        "X-Trace-Id": newTraceId(),
        "Accept-Language": getLocale(),
        ...(csrf ? { "X-CSRF-Token": csrf } : {}),
        ...(headers as Record<string, string> | undefined),
      },
    });
  };

  let response = await send();
  let text = await response.text();
  let body: unknown = text ? (JSON.parse(text) as unknown) : {};
  const canRefresh = !skipAuthRefresh
    && !NO_REFRESH_PREFIXES.some((prefix) => path.startsWith(prefix));
  const envelope = (body ?? {}) as Envelope;
  const refreshableCode = envelope.error?.code === "UNAUTHORIZED"
    || envelope.error?.code === "TOKEN_EXPIRED";
  if (
    response.status === 401
    && canRefresh
    && refreshableCode
    && await refreshAccessToken()
  ) {
    response = await send();
    text = await response.text();
    body = text ? (JSON.parse(text) as unknown) : {};
  }

  if (!response.ok) {
    const env = (body ?? {}) as Envelope;
    const error = new ApiError(
      response.status,
      env.error?.code ?? "INTERNAL_ERROR",
      env.error?.message ?? `HTTP ${response.status}`,
      env.error?.traceId,
      env.error?.details ?? {},
    );
    if (response.status === 401 && !skipUnauthorized) fireUnauthorizedOnce();
    throw error;
  }
  return body as T;
}

/** Error code -> the UI behavior it maps to (docs/49 §7.3). */
export type ErrorIntent =
  | "login" // 401: session gone, go to /login (returnTo preserved)
  | "forbidden" // 403: show Forbidden state
  | "not-found" // 404: empty state, no existence leak
  | "conflict" // 409: toast + refresh the object
  | "validation" // 400/422: field errors, keep input
  | "rate-limit" // 429: cooldown
  | "server"; // 5xx / unknown: retryable ErrorState + traceId

/**
 * Human-readable message for toasts/error states. Keeps the server message,
 * adds structured validation/conflict reasons when the server only sent a
 * generic code, and exposes the trace id for 5xx troubleshooting.
 */
export function apiErrorMessage(error: unknown, fallback = "操作失败"): string {
  if (error instanceof ApiError) {
    const message = error.message && error.message !== error.code
      ? error.message
      : "";
    const reason = typeof error.details?.reason === "string"
      ? error.details.reason.trim()
      : "";
    let text = message || reason || error.code || fallback;
    if (!message && reason && error.code) {
      text = `${error.code}: ${reason}`;
    } else if (
      message
      && error.code === "VALIDATION_FAILED"
      && reason
      && !message.includes(reason)
    ) {
      text = `${message}: ${reason}`;
    }
    if (error.traceId && error.status >= 500) {
      text = `${text} [${error.traceId}]`;
    }
    return text;
  }
  if (error instanceof Error && error.message) return error.message;
  return fallback;
}

export function errorIntent(error: ApiError): ErrorIntent {
  switch (error.status) {
    case 401:
      return "login";
    case 403:
      return "forbidden";
    case 404:
      return "not-found";
    case 409:
      return "conflict";
    case 422:
      return "validation";
    case 400:
      return error.code === "VALIDATION_FAILED" ? "validation" : "server";
    case 429:
      return "rate-limit";
    default:
      return "server";
  }
}
