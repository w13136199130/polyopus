/**
 * Generated-contract operation caller (LV3-01).
 *
 * Route keys, path/query parameters and response/body types all come from
 * `openapi.gen.ts` (derived from the live FastAPI OpenAPI document). Domain
 * endpoint wrappers keep their ergonomic argument shapes while the wire
 * contract has one generated source.
 */

import { apiFetch } from "./client";
import type {
  OpenApiOperations,
  OpenApiPathParams,
  OpenApiQuery,
  OpenApiRequestBody,
  OpenApiResponse,
  OpenApiRouteKey,
} from "./openapi.gen";

type QueryScalar = string | number | boolean | null | undefined;

export type OpenApiCallInput<K extends OpenApiRouteKey> = {
  path?: Partial<OpenApiPathParams<K>>;
  query?: Partial<OpenApiQuery<K>>;
  headers?: Record<string, string>;
  signal?: AbortSignal;
  skipUnauthorized?: boolean;
  form?: FormData;
} & ("requestBody" extends keyof OpenApiOperations[K]
  ? { body?: OpenApiRequestBody<K> }
  : { body?: never });

/** Split a generated route key into its HTTP method and relative path. */
export function routeMetadata(key: OpenApiRouteKey): [string, string] {
  const separator = key.indexOf(" ");
  const method = key.slice(0, separator);
  const fullPath = key.slice(separator + 1);
  const relative = fullPath.startsWith("/api/v1")
    ? fullPath.slice("/api/v1".length)
    : fullPath;
  return [method, relative || "/"];
}

/** Resolve generated path parameters into an encoded `/api/v1`-relative URL. */
export function resolveOpenApiPath<K extends OpenApiRouteKey>(
  key: K,
  params?: Partial<OpenApiPathParams<K>>,
): string {
  const [, relative] = routeMetadata(key);
  const values = (params ?? {}) as Record<string, unknown>;
  return relative.replace(/\{([^}]+)\}/g, (_match, name: string) => {
    const value = values[name];
    if (value === undefined || value === null || value === "") {
      throw new Error(`missing path parameter "${name}" for ${key}`);
    }
    return encodeURIComponent(String(value));
  });
}

/** Call one operation by its generated route key with typed path/query/body. */
export async function callOpenApi<K extends OpenApiRouteKey>(
  key: K,
  input: OpenApiCallInput<K> = {},
): Promise<OpenApiResponse<K>> {
  const [method] = routeMetadata(key);
  const path = resolveOpenApiPath(key, input.path);
  const query = new URLSearchParams();
  for (const [name, raw] of Object.entries(
    (input.query ?? {}) as Record<string, QueryScalar>,
  )) {
    if (raw === undefined || raw === null || raw === "") continue;
    query.set(name, String(raw));
  }
  const suffix = query.toString();
  const url = `${path}${suffix ? `?${suffix}` : ""}`;
  const body: BodyInit | undefined = input.form
    ? input.form
    : "body" in input && input.body !== undefined
      ? JSON.stringify(input.body)
      : undefined;
  return apiFetch<OpenApiResponse<K>>(url, {
    method,
    ...(body !== undefined ? { body } : {}),
    ...(input.headers ? { headers: input.headers } : {}),
    ...(input.signal ? { signal: input.signal } : {}),
    ...(input.skipUnauthorized ? { skipUnauthorized: true } : {}),
  });
}

export type { OpenApiRouteKey, OpenApiResponse, OpenApiRequestBody };
