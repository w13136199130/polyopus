"""OpenAPI 3.x / Swagger 2.0 import parser and HTTP tool executor (G-CAP-03).

The importer turns a small, safe subset of an OpenAPI document into tool
definitions and per-tool request metadata. Execution goes through the shared
pinned egress transport (SSRF protected, no automatic redirects) with
write-only credentials stored inside the connector's encrypted config.
"""

from __future__ import annotations

import base64
import hashlib
import http.client
import json
import re
import secrets
import time
import urllib.parse
from contextvars import ContextVar
from typing import Any

import yaml  # type: ignore[import-untyped]

from polyopus.domains.connectors import oauth_generic
from polyopus.platform.errors import AppError
from polyopus.platform.security import egress

MAX_SPEC_BYTES = 2 * 1024 * 1024
MAX_OPERATIONS = 200
MAX_RESPONSE_BYTES = 256 * 1024
MAX_RESPONSE_CHARS = 4000
DEFAULT_TIMEOUT_SECONDS = 10.0
MIN_TIMEOUT_SECONDS = 1.0
MAX_TIMEOUT_SECONDS = 60.0
DEFAULT_RATE_LIMIT_PER_MINUTE = 60
SUPPORTED_METHODS = ("get", "post", "put", "patch", "delete")
_HTTP_METHODS = frozenset({
    "get", "put", "post", "delete", "options", "head", "patch", "trace",
})
_SCHEMA_KEYS = (
    "type", "format", "items", "enum", "default", "minimum", "maximum",
    "exclusiveMinimum", "exclusiveMaximum", "minLength", "maxLength",
    "pattern", "minItems", "maxItems", "uniqueItems", "additionalProperties",
    "nullable", "oneOf", "anyOf", "allOf",
)
_OPERATION_EXTENSIONS = {
    "cacheTtlSeconds": "cacheTtlSeconds",
    "rateLimitPerMinute": "rateLimitPerMinute",
    "costMicros": "costMicros",
    "risk": "risk",
    "sideEffects": "sideEffects",
}


def _spec_error(reason: str, message: str = "") -> AppError:
    return AppError(
        "OPENAPI_SPEC_INVALID",
        message=message or "OpenAPI 文档无法解析或缺少必需字段",
        details={"reason": reason},
    )


def _import_error(reason: str, message: str = "") -> AppError:
    return AppError(
        "OPENAPI_IMPORT_FAILED",
        message=message or "OpenAPI 文档导入失败",
        details={"reason": reason},
    )


def _validation_error(field: str, reason: str, **extra: Any) -> AppError:
    return AppError(
        "VALIDATION_FAILED",
        details={"field": field, "reason": reason, **extra},
    )


# ---- auth / config ----------------------------------------------------------


def normalize_auth(raw: Any) -> dict[str, Any]:
    """Validate auth input and return the canonical encrypted-config shape."""
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise _validation_error("auth", "object_required")
    auth_type = str(
        raw.get("type") or raw.get("kind") or raw.get("scheme") or ""
    ).strip().lower()
    token = raw.get("token")
    if token is None:
        token = raw.get("bearer")
    if token is None:
        token = raw.get("accessToken")
    if token is None:
        token = raw.get("access_token")
    api_key = raw.get("apiKey")
    if api_key is None:
        api_key = raw.get("api_key")
    username = raw.get("username")
    password = raw.get("password")
    if not auth_type:
        if api_key is not None:
            auth_type = "apikey"
        elif token:
            auth_type = "bearer"
        elif username is not None or password is not None:
            auth_type = "basic"
        else:
            auth_type = "none"
    result: dict[str, Any] = {}
    if auth_type in ("none", ""):
        result = {"type": "none"}
    elif auth_type in ("bearer", "token"):
        value = str(token or "").strip()
        if not value:
            raise _validation_error("auth", "token_required")
        prefix = raw.get("prefix")
        result = {
            "type": "bearer",
            "token": value,
            "prefix": "Bearer" if prefix is None else str(prefix),
        }
    elif auth_type in ("apikey", "api_key", "api-key"):
        key = api_key if api_key is not None else token
        value = str(key or "").strip()
        if not value:
            raise _validation_error("auth", "api_key_required")
        where = str(raw.get("in") or "header").strip().lower()
        if where not in ("header", "query"):
            raise _validation_error("auth", "invalid_location", location=where)
        name = str(
            raw.get("headerName") or raw.get("header")
            or raw.get("queryName") or raw.get("query")
            or raw.get("name")
            or ("X-API-Key" if where == "header" else "api_key")
        ).strip()
        if not name:
            raise _validation_error("auth", "name_required")
        result = {
            "type": "api_key", "apiKey": value, "in": where, "name": name,
        }
    elif auth_type in ("basic", "http_basic"):
        user = str(username or "")
        secret = str(password or "")
        if not user and not secret:
            raise _validation_error("auth", "credentials_required")
        result = {"type": "basic", "username": user, "password": secret}
    elif auth_type in ("oauth2", "oauth"):
        authorize = str(
            raw.get("authorizeUrl") or raw.get("authorizationUrl")
            or raw.get("authorize_url") or raw.get("authorization_url") or ""
        ).strip()
        token_url = str(
            raw.get("tokenUrl") or raw.get("token_url") or ""
        ).strip()
        client_id_value = str(
            raw.get("clientId") or raw.get("client_id") or ""
        ).strip()
        if not authorize:
            raise _validation_error("auth", "authorize_url_required")
        if not token_url:
            raise _validation_error("auth", "token_url_required")
        if not client_id_value:
            raise _validation_error("auth", "client_id_required")
        fmt = str(
            raw.get("tokenRequestFormat") or raw.get("token_request_format")
            or "form"
        ).strip().lower()
        if fmt not in ("form", "json"):
            raise _validation_error("auth", "invalid_token_request_format")
        raw_scopes = raw.get("scopes", raw.get("scope"))
        if isinstance(raw_scopes, str):
            scopes = [item for item in raw_scopes.replace(",", " ").split() if item]
        elif isinstance(raw_scopes, list):
            scopes = [str(item).strip() for item in raw_scopes if str(item).strip()]
        else:
            scopes = []
        allowed = [
            str(item).strip()
            for item in (
                raw.get("allowedScopes", raw.get("allowed_scopes")) or []
            )
            if str(item).strip()
        ] if isinstance(
            raw.get("allowedScopes", raw.get("allowed_scopes")), list
        ) else []
        result = {
            "type": "oauth2",
            "authorizeUrl": authorize,
            "tokenUrl": token_url,
            "clientId": client_id_value,
            "clientSecret": str(
                raw.get("clientSecret") or raw.get("client_secret") or ""
            ),
            "scopes": scopes,
            "tokenRequestFormat": fmt,
        }
        if allowed:
            result["allowedScopes"] = allowed
        if raw.get("revokeUrl") or raw.get("revoke_url"):
            result["revokeUrl"] = str(
                raw.get("revokeUrl") or raw.get("revoke_url")
            ).strip()
        if raw.get("redirectUri") or raw.get("redirect_uri"):
            result["redirectUri"] = str(
                raw.get("redirectUri") or raw.get("redirect_uri")
            ).strip()
    else:
        raise _validation_error(
            "auth", "unsupported_auth_type", authType=auth_type,
        )
    headers = raw.get("headers")
    if headers is not None:
        if not isinstance(headers, dict):
            raise _validation_error("auth", "headers_object_required")
        clean_headers: dict[str, str] = {}
        for key, value in headers.items():
            name = str(key).strip()
            if not name:
                continue
            if not isinstance(value, (str, int, float, bool)):
                raise _validation_error(
                    "auth", "header_value_scalar_required", header=name,
                )
            clean_headers[name] = str(value)
        if clean_headers:
            result["headers"] = clean_headers
    timeout = raw.get("timeoutSeconds", raw.get("timeout_seconds"))
    if timeout is not None:
        try:
            parsed_timeout = float(timeout)
        except (TypeError, ValueError) as exc:
            raise _validation_error(
                "auth", "timeout_invalid",
            ) from exc
        result["timeoutSeconds"] = max(
            MIN_TIMEOUT_SECONDS, min(MAX_TIMEOUT_SECONDS, parsed_timeout),
        )
    if raw.get("allowPrivateNetwork") or raw.get("allow_private_network"):
        result["allowPrivateNetwork"] = True
    return result


def auth_headers(auth: dict[str, Any]) -> dict[str, str]:
    headers: dict[str, str] = {}
    raw_headers = auth.get("headers")
    if isinstance(raw_headers, dict):
        for key, value in raw_headers.items():
            if str(key).strip():
                headers[str(key)] = str(value)
    kind = str(auth.get("type") or "none")
    if kind == "bearer":
        token = str(auth.get("token") or "")
        prefix = str(auth.get("prefix") or "Bearer").strip()
        headers["Authorization"] = (
            f"{prefix} {token}".strip() if prefix else token
        )
    elif kind == "basic":
        raw = f"{auth.get('username') or ''}:{auth.get('password') or ''}"
        encoded = base64.b64encode(raw.encode("utf-8")).decode("ascii")
        headers["Authorization"] = f"Basic {encoded}"
    elif kind == "api_key" and str(auth.get("in") or "") == "header":
        headers[str(auth.get("name") or "X-API-Key")] = str(
            auth.get("apiKey") or ""
        )
    return headers


def auth_query(auth: dict[str, Any]) -> list[tuple[str, str]]:
    if (
        str(auth.get("type") or "") == "api_key"
        and str(auth.get("in") or "") == "query"
    ):
        return [(
            str(auth.get("name") or "api_key"),
            str(auth.get("apiKey") or ""),
        )]
    return []


def timeout_of(config: dict[str, Any]) -> float:
    raw = config.get("timeoutSeconds")
    if raw is None:
        auth = config.get("auth")
        if isinstance(auth, dict):
            raw = auth.get("timeoutSeconds")
    try:
        value = float(raw if raw is not None else DEFAULT_TIMEOUT_SECONDS)
    except (TypeError, ValueError):
        value = DEFAULT_TIMEOUT_SECONDS
    return max(MIN_TIMEOUT_SECONDS, min(MAX_TIMEOUT_SECONDS, value))


def validate_config(config: dict[str, Any]) -> list[str]:
    """Local validation only; never performs network/DNS I/O."""
    errors: list[str] = []
    base_url = str(config.get("baseUrl") or "").strip()
    if not base_url:
        errors.append("baseUrl required")
    else:
        try:
            egress.validate_url(
                base_url,
                field="baseUrl",
                resolve=False,
                require_https=None,
                allow_private=bool(config.get("allowPrivateNetwork")),
            )
        except AppError as exc:
            reason = str(exc.details.get("reason") or exc.code)
            errors.append(f"baseUrl: {reason}")
    try:
        normalized = normalize_auth(config.get("auth") or {})
    except AppError as exc:
        reason = str(exc.details.get("reason") or exc.code)
        errors.append(f"auth: {reason}")
    else:
        if normalized.get("type") == "oauth2":
            errors.extend(oauth_generic.validate_config(config))
    operations = config.get("operations")
    if not isinstance(operations, dict) or not operations:
        errors.append("operations required")
    return errors


# ---- spec fetching / parsing ------------------------------------------------


def fetch_spec(
    url: str,
    *,
    auth: dict[str, Any] | None = None,
    allow_private: bool = False,
) -> dict[str, Any]:
    headers = {
        "Accept": "application/json, application/yaml, text/yaml;q=0.8, */*;q=0.2",
        "User-Agent": "PolyOpus-OpenAPI/1.0",
        **auth_headers(auth or {}),
    }
    try:
        response = egress.pinned_http_request(
            "GET",
            url,
            headers=headers,
            timeout=10.0,
            field="url",
            max_bytes=MAX_SPEC_BYTES,
            allow_private=allow_private,
        )
    except AppError as exc:
        reason = str(exc.details.get("reason") or exc.code)
        if reason == "private_target_blocked":
            raise AppError(
                "CONNECTOR_NETWORK_BLOCKED",
                details={
                    "host": str(exc.details.get("host") or ""),
                    "reason": "private_or_reserved_target",
                },
            ) from exc
        if reason in (
            "scheme must be http/https",
            "credentials in url are not allowed",
            "missing host",
            "invalid port",
        ):
            raise AppError(
                "VALIDATION_FAILED",
                details={"field": "url", "reason": reason},
            ) from exc
        raise _import_error(
            "spec_fetch_failed", f"拉取 OpenAPI 文档失败：{reason}",
        ) from exc
    except (TimeoutError, OSError, http.client.HTTPException, ValueError) as exc:
        raise _import_error(
            "network_error", f"拉取 OpenAPI 文档失败：{exc}",
        ) from exc
    if response.status >= 400:
        raise AppError(
            "OPENAPI_IMPORT_FAILED",
            message=f"OpenAPI 文档地址返回 HTTP {response.status}",
            details={
                "reason": "spec_http_error",
                "statusCode": int(response.status),
            },
        )
    if response.truncated or len(response.body) > MAX_SPEC_BYTES:
        raise _import_error(
            "spec_too_large",
            f"OpenAPI 文档超过 {MAX_SPEC_BYTES} 字节上限",
        )
    text = response.body.decode("utf-8", errors="replace")
    parsed = parse_spec_text(text)
    if not isinstance(parsed, dict):
        raise _spec_error("root_object_required")
    return parsed


def parse_spec_text(text: str) -> Any:
    try:
        return json.loads(text)
    except ValueError:
        pass
    try:
        value = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise _spec_error("invalid_document", f"OpenAPI 文档无法解析：{exc}") from exc
    if value is None:
        raise _spec_error("empty_document")
    return value


def oauth2_scheme_defaults(spec: dict[str, Any]) -> dict[str, Any]:
    """Extract OAuth2 authorization-code endpoints/scopes from a spec, if any."""
    candidates: list[dict[str, Any]] = []
    components = spec.get("components")
    if isinstance(components, dict):
        schemes = components.get("securitySchemes")
        if isinstance(schemes, dict):
            candidates.extend(
                value for value in schemes.values() if isinstance(value, dict)
            )
    security_defs = spec.get("securityDefinitions")
    if isinstance(security_defs, dict):
        candidates.extend(
            value for value in security_defs.values() if isinstance(value, dict)
        )
    for scheme in candidates:
        if str(scheme.get("type") or "").lower() != "oauth2":
            continue
        flows = scheme.get("flows")
        if isinstance(flows, dict):
            auth_code = flows.get("authorizationCode")
            if isinstance(auth_code, dict):
                scopes = auth_code.get("scopes")
                return {
                    "authorizeUrl": str(
                        auth_code.get("authorizationUrl")
                        or auth_code.get("authorizeUrl") or ""
                    ),
                    "tokenUrl": str(
                        auth_code.get("tokenUrl") or auth_code.get("refreshUrl")
                        or ""
                    ),
                    "scopes": list(scopes) if isinstance(scopes, dict) else [],
                }
            client_creds = flows.get("clientCredentials")
            if isinstance(client_creds, dict):
                cc_scopes = client_creds.get("scopes")
                return {
                    "tokenUrl": str(client_creds.get("tokenUrl") or ""),
                    "scopes": list(cc_scopes) if isinstance(cc_scopes, dict) else [],
                }
            implicit = flows.get("implicit")
            if isinstance(implicit, dict):
                imp_scopes = implicit.get("scopes")
                return {
                    "authorizeUrl": str(implicit.get("authorizationUrl") or ""),
                    "scopes": list(imp_scopes) if isinstance(imp_scopes, dict) else [],
                }
        flow = str(scheme.get("flow") or "").lower()
        scopes = scheme.get("scopes")
        if flow in ("accesscode", "authorizationcode", "authorization_code"):
            return {
                "authorizeUrl": str(
                    scheme.get("authorizationUrl")
                    or scheme.get("authorizeUrl") or ""
                ),
                "tokenUrl": str(scheme.get("tokenUrl") or ""),
                "scopes": list(scopes) if isinstance(scopes, dict) else [],
            }
        if flow == "application":
            return {
                "tokenUrl": str(scheme.get("tokenUrl") or ""),
                "scopes": list(scopes) if isinstance(scopes, dict) else [],
            }
    return {}


def _pointer(doc: dict[str, Any], ref: str) -> Any:
    if not ref.startswith("#/"):
        return None
    node: Any = doc
    for raw_part in ref[2:].split("/"):
        part = raw_part.replace("~1", "/").replace("~0", "~")
        if isinstance(node, dict) and part in node:
            node = node[part]
        elif isinstance(node, list):
            try:
                node = node[int(part)]
            except (ValueError, IndexError):
                return None
        else:
            return None
    return node


class _RefResolver:
    """Fetches external $ref documents (bounded, pinned egress, cached)."""

    def __init__(
        self,
        root: dict[str, Any],
        *,
        spec_url: str | None,
        auth: dict[str, Any] | None = None,
        allow_private: bool = False,
    ) -> None:
        self.root = root
        self.spec_url = spec_url
        self.auth = auth or {}
        self.allow_private = allow_private
        self._docs: dict[str, dict[str, Any]] = {}

    def absolute(self, base: str | None, ref_file: str) -> str | None:
        if ref_file.startswith(("http://", "https://")):
            return ref_file
        if not base:
            return None
        return urllib.parse.urljoin(base, ref_file)

    def fetch(self, url: str) -> dict[str, Any]:
        cached = self._docs.get(url)
        if cached is not None:
            return cached
        if self.spec_url and url == self.spec_url:
            self._docs[url] = self.root
            return self.root
        headers = {
            "Accept": "application/json, application/yaml, text/yaml;q=0.8, */*;q=0.2",
            "User-Agent": "PolyOpus-OpenAPI/1.0",
            **auth_headers(self.auth),
        }
        try:
            response = egress.pinned_http_request(
                "GET", url, headers=headers, timeout=10.0, field="ref",
                max_bytes=MAX_SPEC_BYTES, allow_private=self.allow_private,
            )
        except (TimeoutError, OSError, http.client.HTTPException, ValueError) as exc:
            raise _import_error(
                "ref_fetch_failed", f"拉取外部 $ref 失败：{exc}",
            ) from exc
        if response.status >= 400 or response.truncated:
            raise _import_error(
                "ref_fetch_failed", f"外部 $ref 返回异常（{response.status}）",
            )
        parsed = parse_spec_text(response.body.decode("utf-8", errors="replace"))
        if not isinstance(parsed, dict):
            raise _import_error("ref_invalid_document", "外部 $ref 文档不是对象")
        self._docs[url] = parsed
        return parsed


_CURRENT_RESOLVER: ContextVar[_RefResolver | None] = ContextVar(
    "polyopus_openapi_resolver", default=None,
)


def _resolve(
    doc: dict[str, Any],
    node: Any,
    warnings: list[str],
    *,
    depth: int = 0,
    stack: tuple[str, ...] = (),
    base_url: str | None = None,
) -> Any:
    if depth > 24:
        warnings.append("schema recursion depth limit reached; kept shallow object")
        return {}
    if isinstance(node, dict):
        ref = node.get("$ref")
        if isinstance(ref, str):
            if ref.startswith("#/"):
                if ref in stack:
                    warnings.append(f"cyclic $ref detected: {ref}")
                    return {}
                target = _pointer(doc, ref)
                if target is None:
                    warnings.append(f"unresolved $ref: {ref}")
                    return {}
                return _resolve(
                    doc, target, warnings, depth=depth + 1, stack=(*stack, ref),
                    base_url=base_url,
                )
            file_part, _, pointer = ref.partition("#")
            resolver = _CURRENT_RESOLVER.get()
            if not file_part or resolver is None:
                warnings.append(f"external $ref not supported: {ref[:120]}")
                return {}
            absolute = resolver.absolute(base_url or resolver.spec_url, file_part)
            if not absolute:
                warnings.append(
                    f"external $ref needs a base URL: {ref[:120]}"
                )
                return {}
            key = f"{absolute}#{pointer}"
            if key in stack:
                warnings.append(f"cyclic $ref detected: {ref[:120]}")
                return {}
            try:
                external = resolver.fetch(absolute)
            except AppError as exc:
                warnings.append(
                    f"external $ref fetch failed ({ref[:120]}): {exc.code}"
                )
                return {}
            target = _pointer(external, f"#{pointer}") if pointer else external
            if target is None:
                warnings.append(f"unresolved $ref: {ref[:120]}")
                return {}
            return _resolve(
                external, target, warnings, depth=depth + 1,
                stack=(*stack, key), base_url=absolute,
            )
        return {
            str(key): _resolve(
                doc, value, warnings, depth=depth + 1, stack=stack,
                base_url=base_url,
            )
            for key, value in node.items()
        }
    if isinstance(node, list):
        return [
            _resolve(
                doc, item, warnings, depth=depth + 1, stack=stack,
                base_url=base_url,
            )
            for item in node
        ]
    return node


def _slug(value: str, fallback: str) -> str:
    clean = re.sub(r"[^A-Za-z0-9_-]+", "_", value or "").strip("_")
    if not clean:
        clean = fallback
    if clean[0].isdigit():
        clean = f"t_{clean}"
    return clean[:64]


def _path_slug(path: str, method: str) -> str:
    parts = [
        re.sub(r"[^A-Za-z0-9]+", "_", part).strip("_")
        for part in path.split("/")
        if part.strip("/")
    ]
    joined = "_".join(part for part in parts if part) or "root"
    return _slug(f"{method}_{joined}", "operation")


def _server_base_url(
    spec: dict[str, Any],
    *,
    version: str,
    spec_url: str | None,
    warnings: list[str],
) -> str:
    if version.startswith("3."):
        servers = spec.get("servers")
        if isinstance(servers, list) and servers and isinstance(servers[0], dict):
            raw = str(servers[0].get("url") or "").strip()
            if raw:
                variables = servers[0].get("variables")
                if isinstance(variables, dict):
                    def replace(match: re.Match[str]) -> str:
                        variable = variables.get(match.group(1))
                        if isinstance(variable, dict) and "default" in variable:
                            return str(variable["default"])
                        warnings.append(
                            f"server variable {match.group(1)!r} has no default"
                        )
                        return match.group(0)

                    raw = re.sub(r"\{([^}]+)\}", replace, raw)
                if raw.startswith("/") and spec_url:
                    parsed = urllib.parse.urlsplit(spec_url)
                    raw = urllib.parse.urlunsplit(
                        (parsed.scheme, parsed.netloc, raw, "", ""),
                    )
                return raw
        return ""
    host = str(spec.get("host") or "").strip()
    base_path = str(spec.get("basePath") or "").strip()
    schemes = spec.get("schemes")
    scheme = (
        str(schemes[0])
        if isinstance(schemes, list) and schemes else "https"
    )
    if host:
        return f"{scheme}://{host}{base_path}"
    return ""


def _parameter_schema(param: dict[str, Any]) -> dict[str, Any]:
    schema = param.get("schema")
    if isinstance(schema, dict):
        return dict(schema)
    inferred = {
        key: param[key] for key in _SCHEMA_KEYS if key in param
    }
    if "type" not in inferred:
        inferred["type"] = "string"
    return inferred


def _unique_arg_name(
    desired: str,
    used: set[str],
    *,
    where: str,
    param_name: str,
    warnings: list[str],
) -> str:
    base = desired or param_name
    if base not in used:
        used.add(base)
        return base
    candidate = f"{where}_{base}"
    index = 2
    while candidate in used:
        candidate = f"{where}_{base}_{index}"
        index += 1
    used.add(candidate)
    warnings.append(
        f"parameter {param_name!r} conflicts with existing argument; "
        f"renamed to {candidate!r}"
    )
    return candidate


def _is_binary_property(schema: dict[str, Any]) -> bool:
    fmt = str(schema.get("format") or "").strip().lower()
    kind = str(schema.get("type") or "").strip().lower()
    return (
        fmt in ("binary", "byte")
        or kind == "file"
        or bool(schema.get("contentMediaType"))
        or bool(schema.get("contentEncoding") == "base64")
    )


def _merge_body_schema(
    schema: dict[str, Any],
    *,
    kind: str,
    content_type: str,
    required: bool,
    properties: dict[str, Any],
    required_list: list[str],
    used: set[str],
    arg_prefix: str,
    warnings: list[str],
) -> dict[str, Any]:
    if isinstance(schema.get("properties"), dict):
        fields: dict[str, str] = {}
        required_fields: list[str] = []
        binary_fields: list[str] = []
        raw_required = schema.get("required")
        required_names = (
            {str(item) for item in raw_required}
            if isinstance(raw_required, list) else set()
        )
        for prop_name, raw_prop in schema["properties"].items():
            prop_name = str(prop_name)
            prop_schema = (
                raw_prop if isinstance(raw_prop, dict) else {"type": "string"}
            )
            desired = prop_name
            if desired in used:
                desired = f"{arg_prefix}_{prop_name}"
                warnings.append(
                    f"body field {prop_name!r} conflicts with parameter; "
                    f"renamed to {desired!r}"
                )
            arg_name = _unique_arg_name(
                desired, used, where=arg_prefix, param_name=prop_name,
                warnings=warnings,
            )
            fields[arg_name] = prop_name
            if kind == "multipart" and _is_binary_property(prop_schema):
                binary_fields.append(prop_name)
                if not str(prop_schema.get("description") or "").strip():
                    prop_schema = {
                        **prop_schema,
                        "description": (
                            "文件内容：base64 字符串或 "
                            "{filename, contentBase64, mime}"
                        ),
                    }
            properties[arg_name] = prop_schema
            if prop_name in required_names:
                required_list.append(arg_name)
                required_fields.append(arg_name)
        meta: dict[str, Any] = {
            "kind": kind,
            "contentType": content_type,
            "fields": fields,
            "requiredFields": required_fields,
            "required": bool(required),
        }
        if kind == "multipart":
            meta["binaryFields"] = binary_fields
        return meta
    arg_name = _unique_arg_name(
        "body", used, where=arg_prefix, param_name="body", warnings=warnings,
    )
    properties[arg_name] = schema or {"type": "object"}
    if required:
        required_list.append(arg_name)
    return {
        "kind": kind,
        "contentType": content_type,
        "arg": arg_name,
        "required": bool(required),
    }


def _request_body_meta(
    doc: dict[str, Any],
    op: dict[str, Any],
    *,
    version: str,
    properties: dict[str, Any],
    required_list: list[str],
    used: set[str],
    warnings: list[str],
) -> dict[str, Any] | None:
    raw_body = op.get("requestBody")
    if isinstance(raw_body, dict):
        body = _resolve(doc, raw_body, warnings)
        if not isinstance(body, dict):
            return None
        content = body.get("content")
        if not isinstance(content, dict) or not content:
            return None
        media = ""
        if "application/json" in content:
            media = "application/json"
        else:
            media = next(
                (str(key) for key in content if "json" in str(key).lower()),
                "",
            )
        if not media:
            if "application/x-www-form-urlencoded" in content:
                media = "application/x-www-form-urlencoded"
            elif "multipart/form-data" in content:
                media = "multipart/form-data"
            else:
                media = str(next(iter(content)))
        media_obj = content.get(media) if isinstance(content, dict) else {}
        schema = (
            media_obj.get("schema") if isinstance(media_obj, dict) else None
        )
        schema = _resolve(doc, schema or {}, warnings)
        if not isinstance(schema, dict):
            schema = {}
        if "json" in media.lower():
            return _merge_body_schema(
                schema, kind="json", content_type=media,
                required=bool(body.get("required")),
                properties=properties, required_list=required_list,
                used=used, arg_prefix="body", warnings=warnings,
            )
        if media.lower() in (
            "application/x-www-form-urlencoded", "multipart/form-data",
        ):
            return _merge_body_schema(
                schema,
                kind="multipart" if media.lower() == "multipart/form-data" else "form",
                content_type=media,
                required=bool(body.get("required")),
                properties=properties, required_list=required_list,
                used=used, arg_prefix="body", warnings=warnings,
            )
        warnings.append(f"unsupported request media {media!r}; sent as raw text")
        arg_name = _unique_arg_name(
            "body", used, where="body", param_name="body", warnings=warnings,
        )
        properties[arg_name] = schema or {"type": "string"}
        if body.get("required"):
            required_list.append(arg_name)
        return {
            "kind": "raw",
            "contentType": media,
            "arg": arg_name,
            "required": bool(body.get("required")),
        }
    if version == "2.0":
        # Swagger 2.0 body/formData parameters are handled by the caller.
        return None
    return None


def _operation_tuning(
    spec: dict[str, Any], op: dict[str, Any],
) -> dict[str, Any]:
    spec_ext = spec.get("x-polyopus")
    op_ext = op.get("x-polyopus")
    merged: dict[str, Any] = {}
    for source in (spec_ext, op_ext):
        if isinstance(source, dict):
            merged.update(source)
    tuning: dict[str, Any] = {}
    for key in _OPERATION_EXTENSIONS:
        if key in merged:
            tuning[key] = merged[key]
    return tuning


def _coerce_nonneg_int(value: Any, default: int) -> int:
    try:
        parsed = int(float(value))
    except (TypeError, ValueError):
        return default
    return max(0, parsed)


def _coerce_nonneg_float(value: Any, default: float) -> float:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return default
    return max(0.0, parsed)


def _parse_operation(
    doc: dict[str, Any],
    spec: dict[str, Any],
    *,
    version: str,
    path: str,
    method: str,
    path_item: dict[str, Any],
    op: dict[str, Any],
    used_names: set[str],
    warnings: list[str],
) -> dict[str, Any]:
    raw_op_id = str(op.get("operationId") or "").strip()
    fallback = _path_slug(path, method)
    desired_name = _slug(raw_op_id or fallback, fallback)
    tool_name = desired_name
    index = 2
    while tool_name in used_names:
        tool_name = f"{desired_name[:56]}_{index}"
        index += 1
    if tool_name != desired_name:
        warnings.append(
            f"duplicate operationId {desired_name!r}; renamed {tool_name!r}"
        )
    if isinstance(op.get("callbacks"), dict) and op["callbacks"]:
        warnings.append(f"callbacks not imported on {method.upper()} {path}")
    raw_responses = op.get("responses")
    if isinstance(raw_responses, dict):
        for response_obj in raw_responses.values():
            if isinstance(response_obj, dict) and response_obj.get("links"):
                warnings.append(
                    f"response links not imported on {method.upper()} {path}"
                )
                break
    used_names.add(tool_name)

    properties: dict[str, Any] = {}
    required_list: list[str] = []
    used_args: set[str] = set()
    param_meta: list[dict[str, Any]] = []
    merged_params: dict[tuple[str, str], dict[str, Any]] = {}
    for source in (path_item.get("parameters"), op.get("parameters")):
        if not isinstance(source, list):
            continue
        for raw_param in source:
            param = _resolve(doc, raw_param, warnings)
            if not isinstance(param, dict):
                continue
            name = str(param.get("name") or "").strip()
            where = str(param.get("in") or "query").strip().lower()
            if where in ("body", "formdata"):
                continue
            if not name:
                warnings.append("parameter missing name; skipped")
                continue
            merged_params[(where, name)] = param

    body_meta: dict[str, Any] | None = None
    if version == "2.0":
        body_params: list[dict[str, Any]] = []
        form_params: list[dict[str, Any]] = []
        for source in (path_item.get("parameters"), op.get("parameters")):
            if not isinstance(source, list):
                continue
            for raw_param in source:
                param = _resolve(doc, raw_param, warnings)
                if not isinstance(param, dict):
                    continue
                where = str(param.get("in") or "").strip().lower()
                if where == "body":
                    body_params.append(param)
                elif where == "formdata":
                    form_params.append(param)
        if body_params:
            raw_schema = body_params[-1].get("schema")
            schema = _resolve(doc, raw_schema or {}, warnings)
            if not isinstance(schema, dict):
                schema = {}
            body_meta = _merge_body_schema(
                schema, kind="json", content_type="application/json",
                required=bool(body_params[-1].get("required")),
                properties=properties, required_list=required_list,
                used=used_args, arg_prefix="body", warnings=warnings,
            )
        elif form_params:
            props: dict[str, Any] = {}
            req: list[str] = []
            for param in form_params:
                name = str(param.get("name") or "").strip()
                if not name:
                    continue
                props[name] = _parameter_schema(param)
                if param.get("required"):
                    req.append(name)
            is_multipart = any(
                _is_binary_property(schema)
                for schema in props.values()
                if isinstance(schema, dict)
            )
            body_meta = _merge_body_schema(
                {"type": "object", "properties": props, "required": req},
                kind="multipart" if is_multipart else "form",
                content_type=(
                    "multipart/form-data" if is_multipart
                    else "application/x-www-form-urlencoded"
                ),
                required=True, properties=properties,
                required_list=required_list, used=used_args,
                arg_prefix="body", warnings=warnings,
            )
    else:
        body_meta = _request_body_meta(
            doc, op, version=version, properties=properties,
            required_list=required_list, used=used_args, warnings=warnings,
        )

    for (where, name), param in merged_params.items():
        schema = _resolve(doc, _parameter_schema(param), warnings)
        if not isinstance(schema, dict):
            schema = {"type": "string"}
        description = str(param.get("description") or "").strip()
        if description and "description" not in schema:
            schema = {**schema, "description": description}
        arg_name = _unique_arg_name(
            name, used_args, where=where, param_name=name, warnings=warnings,
        )
        properties[arg_name] = schema
        required = bool(param.get("required")) or where == "path"
        if required:
            required_list.append(arg_name)
        param_meta.append({
            "name": name,
            "in": where,
            "arg": arg_name,
            "required": required,
        })
    # Infer undeclared path placeholders so the tool is still callable.
    declared_path = {
        item["name"] for item in param_meta if item["in"] == "path"
    }
    for placeholder in re.findall(r"\{([^}]+)\}", path):
        if placeholder in declared_path:
            continue
        arg_name = _unique_arg_name(
            placeholder, used_args, where="path",
            param_name=placeholder, warnings=warnings,
        )
        properties[arg_name] = {
            "type": "string", "description": f"path parameter {placeholder}",
        }
        required_list.append(arg_name)
        param_meta.append({
            "name": placeholder, "in": "path", "arg": arg_name,
            "required": True,
        })
        warnings.append(
            f"path parameter {placeholder!r} not declared; inferred string"
        )

    tuning = _operation_tuning(spec, op)
    side_effects_default = method not in ("get", "head")
    side_effects = (
        bool(tuning["sideEffects"])
        if "sideEffects" in tuning else side_effects_default
    )
    risk_default = "high" if side_effects_default else "low"
    risk = str(tuning.get("risk") or risk_default).strip().lower()
    if risk not in ("low", "medium", "high", "critical"):
        warnings.append(f"invalid x-polyopus risk {risk!r}; using {risk_default}")
        risk = risk_default
    cache_ttl = _coerce_nonneg_float(tuning.get("cacheTtlSeconds"), 0.0)
    rate_limit = _coerce_nonneg_int(
        tuning.get("rateLimitPerMinute"), DEFAULT_RATE_LIMIT_PER_MINUTE,
    )
    cost_micros = _coerce_nonneg_int(tuning.get("costMicros"), 0)
    summary = str(op.get("summary") or "").strip()
    description = str(op.get("description") or "").strip()
    if summary and description and summary not in description:
        description = f"{summary}\n{description}"
    elif summary and not description:
        description = summary
    if not description:
        description = f"{method.upper()} {path}"
    description = description[:1200]
    input_schema: dict[str, Any] = {
        "type": "object",
        "properties": properties,
    }
    if required_list:
        # Keep declaration order but avoid duplicate required entries.
        input_schema["required"] = list(dict.fromkeys(required_list))
    operation: dict[str, Any] = {
        "method": method.upper(),
        "path": path,
        "operationId": raw_op_id or tool_name,
        "parameters": param_meta,
        "body": body_meta,
        "summary": summary,
    }
    return {
        "tool_name": tool_name,
        "description": description,
        "input_schema": input_schema,
        "risk": risk,
        "side_effects": side_effects,
        "idempotent": not side_effects,
        "cache_ttl_seconds": cache_ttl,
        "rate_limit_per_minute": rate_limit,
        "cost_micros": cost_micros,
        "operation": operation,
    }


def _import_plan_impl(
    spec: dict[str, Any],
    *,
    spec_url: str | None = None,
    base_url: str | None = None,
    warnings: list[str] | None = None,
) -> dict[str, Any]:
    """Parse a spec into title/version/baseUrl/tool-operation definitions."""
    if not isinstance(spec, dict):
        raise _spec_error("root_object_required")
    notes = warnings if warnings is not None else []
    if isinstance(spec.get("webhooks"), dict) and spec["webhooks"]:
        notes.append("top-level webhooks are not imported as tools")
    openapi_version = spec.get("openapi")
    swagger_version = spec.get("swagger")
    if isinstance(openapi_version, str) and openapi_version.startswith("3."):
        version = openapi_version
    elif str(swagger_version or "") == "2.0":
        version = "2.0"
    else:
        raise _spec_error(
            "unsupported_version",
            "仅支持 OpenAPI 3.x 或 Swagger 2.0 文档",
        )
    info = spec.get("info")
    title = ""
    if isinstance(info, dict):
        title = str(info.get("title") or "").strip()
    resolved_base = (base_url or "").strip() or _server_base_url(
        spec, version=version, spec_url=spec_url, warnings=notes,
    )
    paths = spec.get("paths")
    if not isinstance(paths, dict) or not paths:
        raise _spec_error("paths_required", "OpenAPI 文档缺少 paths")
    operations: list[dict[str, Any]] = []
    used_names: set[str] = set()
    for raw_path, raw_item in paths.items():
        path = str(raw_path)
        if not path.startswith("/"):
            notes.append(f"path {path!r} does not start with '/'; skipped")
            continue
        path_item = _resolve(spec, raw_item, notes)
        if not isinstance(path_item, dict):
            continue
        for method in _HTTP_METHODS:
            if method not in path_item:
                continue
            if method not in SUPPORTED_METHODS:
                notes.append(
                    f"{method.upper()} {path} skipped (method not supported)"
                )
                continue
            op = path_item.get(method)
            if not isinstance(op, dict):
                continue
            if len(operations) >= MAX_OPERATIONS:
                notes.append(
                    f"operation limit {MAX_OPERATIONS} reached; remaining "
                    "operations skipped"
                )
                break
            operations.append(_parse_operation(
                spec, spec, version=version, path=path, method=method,
                path_item=path_item, op=op, used_names=used_names,
                warnings=notes,
            ))
    if not operations:
        raise _spec_error("no_supported_operations")
    return {
        "title": title or "OpenAPI",
        "version": version,
        "baseUrl": resolved_base,
        "operations": operations,
    }


def import_plan(
    spec: dict[str, Any],
    *,
    spec_url: str | None = None,
    base_url: str | None = None,
    warnings: list[str] | None = None,
    auth: dict[str, Any] | None = None,
    allow_private: bool = False,
) -> dict[str, Any]:
    """Parse a spec, resolving external $ref documents with the same egress guard."""
    if not isinstance(spec, dict):
        return _import_plan_impl(
            spec, spec_url=spec_url, base_url=base_url, warnings=warnings,
        )
    resolver = _RefResolver(
        spec, spec_url=spec_url, auth=auth, allow_private=allow_private,
    )
    token = _CURRENT_RESOLVER.set(resolver)
    try:
        return _import_plan_impl(
            spec, spec_url=spec_url, base_url=base_url, warnings=warnings,
        )
    finally:
        _CURRENT_RESOLVER.reset(token)


# ---- execution ---------------------------------------------------------------


def _map_egress_error(exc: AppError) -> AppError:
    if exc.code != "VALIDATION_FAILED":
        return exc
    details = exc.details if isinstance(exc.details, dict) else {}
    reason = str(details.get("reason") or "")
    host = str(details.get("host") or "")
    if reason == "private_target_blocked":
        return AppError(
            "CONNECTOR_NETWORK_BLOCKED",
            details={
                "host": host or "target",
                "reason": "private_or_reserved_target",
            },
        )
    if reason == "cannot_resolve_host":
        return AppError(
            "CONNECTOR_EXECUTION_FAILED",
            details={
                "reason": "url_resolve_failed",
                "message": str(details.get("message") or "")[:160],
            },
        )
    return AppError(
        "CONNECTOR_EXECUTION_FAILED",
        details={"reason": "url_invalid", "detail": reason},
    )


def _safe_header_value(value: str) -> str:
    return value.replace("\\", "_").replace('"', "_").replace("\r", " ").replace("\n", " ")


def _decode_binary_value(prop: str, value: Any) -> tuple[bytes, str, str]:
    if isinstance(value, dict):
        raw_b64 = value.get("contentBase64", value.get("content_base64"))
        if raw_b64 is None:
            content = value.get("content")
            if content is None:
                raise AppError(
                    "VALIDATION_FAILED",
                    details={
                        "field": prop,
                        "reason": "file_content_required",
                        "hint": "{filename, contentBase64, mime}",
                    },
                )
            data = (
                content if isinstance(content, bytes)
                else str(content).encode("utf-8")
            )
        else:
            try:
                data = base64.b64decode(str(raw_b64), validate=True)
            except Exception as exc:  # noqa: BLE001 - caller input
                raise AppError(
                    "VALIDATION_FAILED",
                    details={"field": prop, "reason": "invalid_base64"},
                ) from exc
        filename = str(value.get("filename") or prop)
        mime = str(
            value.get("mime") or value.get("contentType")
            or "application/octet-stream"
        )
        return data, filename, mime
    if isinstance(value, bytes):
        return value, prop, "application/octet-stream"
    if isinstance(value, str):
        if value.startswith("data:") and "," in value:
            header, encoded = value.split(",", 1)
            mime = header[5:].split(";", 1)[0] or "application/octet-stream"
            try:
                return base64.b64decode(encoded, validate=True), prop, mime
            except Exception as exc:  # noqa: BLE001 - caller input
                raise AppError(
                    "VALIDATION_FAILED",
                    details={"field": prop, "reason": "invalid_data_url"},
                ) from exc
        return value.encode("utf-8"), prop, "application/octet-stream"
    return (
        json.dumps(value, ensure_ascii=False).encode("utf-8"),
        prop,
        "application/octet-stream",
    )


def _encode_multipart(
    fields: dict[str, Any], body_meta: dict[str, Any],
) -> tuple[bytes, str]:
    boundary = "----PolyOpusBoundary" + secrets.token_hex(12)
    binary_fields = {
        str(item) for item in (body_meta.get("binaryFields") or [])
    }
    chunks = bytearray()
    for prop, value in fields.items():
        name = _safe_header_value(str(prop))
        chunks.extend(f"--{boundary}\r\n".encode())
        if prop in binary_fields or (
            isinstance(value, dict)
            and ("contentBase64" in value or "content_base64" in value)
        ):
            data, filename, mime = _decode_binary_value(str(prop), value)
            filename = _safe_header_value(filename)
            chunks.extend(
                (
                    f'Content-Disposition: form-data; name="{name}"; '
                    f'filename="{filename}"\r\n'
                    f"Content-Type: {_safe_header_value(mime)}\r\n\r\n"
                ).encode()
            )
            chunks.extend(data)
            chunks.extend(b"\r\n")
        else:
            if isinstance(value, bool):
                text = "true" if value else "false"
            elif isinstance(value, (dict, list)):
                text = json.dumps(value, ensure_ascii=False)
            else:
                text = str(value)
            chunks.extend(
                (
                    f'Content-Disposition: form-data; name="{name}"\r\n\r\n'
                    f"{text}\r\n"
                ).encode()
            )
    chunks.extend(f"--{boundary}--\r\n".encode())
    return bytes(chunks), boundary


def call_operation(
    config: dict[str, Any],
    tool_name: str,
    arguments: dict[str, Any],
) -> dict[str, Any]:
    operations = config.get("operations")
    if not isinstance(operations, dict):
        raise AppError("CONNECTOR_EXECUTION_FAILED", details={
            "reason": "operations_missing",
        })
    operation = operations.get(tool_name)
    if not isinstance(operation, dict):
        raise AppError("NOT_FOUND", details={
            "reason": "operation_missing", "tool": tool_name,
        })
    base_url = str(config.get("baseUrl") or "").strip()
    problems = validate_config(config)
    if problems:
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": "config", "errors": problems},
        )
    auth = config.get("auth") if isinstance(config.get("auth"), dict) else {}
    auth = normalize_auth(auth)
    headers: dict[str, str] = {
        "Accept": "application/json, text/plain;q=0.9, */*;q=0.1",
        "User-Agent": "PolyOpus-OpenAPI/1.0",
        **auth_headers(auth),
    }
    if auth.get("type") == "oauth2":
        access_token = str(config.get("access_token") or "").strip()
        if not access_token:
            raise AppError(
                "CONNECTOR_INVALID_CREDENTIALS",
                message="OpenAPI 连接器尚未完成 OAuth2 授权",
                details={"reason": "authorization_required"},
            )
        token_type = str(config.get("token_type") or "Bearer").strip() or "Bearer"
        headers["Authorization"] = f"{token_type} {access_token}".strip()
    query_pairs: list[tuple[str, str]] = []

    path = str(operation.get("path") or "")
    for meta in operation.get("parameters") or []:
        if not isinstance(meta, dict):
            continue
        where = str(meta.get("in") or "")
        name = str(meta.get("name") or "")
        arg = str(meta.get("arg") or name)
        present = arg in arguments and arguments[arg] is not None
        if not present:
            if meta.get("required"):
                raise AppError("VALIDATION_FAILED", details={
                    "reason": "missing_argument", "parameter": arg,
                })
            continue
        value = arguments[arg]
        if where == "path":
            path = path.replace(
                "{" + name + "}", urllib.parse.quote(str(value), safe=""),
            )
        elif where == "query":
            if isinstance(value, (list, tuple)):
                query_pairs.extend((name, str(item)) for item in value)
            elif isinstance(value, bool):
                query_pairs.append((name, "true" if value else "false"))
            else:
                query_pairs.append((name, str(value)))
        elif where == "header":
            headers[name] = str(value)
    for placeholder in re.findall(r"\{([^}]+)\}", path):
        if placeholder in arguments and arguments[placeholder] is not None:
            path = path.replace(
                "{" + placeholder + "}",
                urllib.parse.quote(str(arguments[placeholder]), safe=""),
            )
        else:
            raise AppError("VALIDATION_FAILED", details={
                "reason": "missing_path_parameter", "parameter": placeholder,
            })
    query_pairs.extend(auth_query(auth))
    base_parts = urllib.parse.urlsplit(base_url)
    op_path = path if path.startswith("/") else f"/{path}"
    merged_path = base_parts.path.rstrip("/") + op_path
    existing_query = urllib.parse.parse_qsl(
        base_parts.query, keep_blank_values=True,
    )
    query = urllib.parse.urlencode([*existing_query, *query_pairs])
    url = urllib.parse.urlunsplit((
        base_parts.scheme, base_parts.netloc, merged_path, query, "",
    ))

    method = str(operation.get("method") or "GET").upper()
    body_meta = operation.get("body")
    json_body: Any = None
    form_body: dict[str, Any] | None = None
    multipart_body: bytes | None = None
    multipart_boundary = ""
    raw_body: bytes | None = None
    if isinstance(body_meta, dict):
        kind = str(body_meta.get("kind") or "json")
        fields = body_meta.get("fields")
        if isinstance(fields, dict) and fields:
            required_fields = body_meta.get("requiredFields")
            if isinstance(required_fields, list):
                for arg in required_fields:
                    if arg not in arguments or arguments[arg] is None:
                        raise AppError("VALIDATION_FAILED", details={
                            "reason": "missing_argument", "parameter": arg,
                        })
            built = {
                str(prop): arguments[arg]
                for arg, prop in fields.items()
                if arg in arguments and arguments[arg] is not None
            }
            if built or body_meta.get("required"):
                if kind == "multipart":
                    multipart_body, multipart_boundary = _encode_multipart(
                        built, body_meta,
                    )
                elif kind == "form":
                    form_body = built
                else:
                    json_body = built
        else:
            arg = str(body_meta.get("arg") or "body")
            value = arguments.get(arg)
            if value is None:
                if body_meta.get("required"):
                    raise AppError("VALIDATION_FAILED", details={
                        "reason": "missing_argument", "parameter": arg,
                    })
            elif kind == "multipart":
                if not isinstance(value, dict):
                    raise AppError(
                        "VALIDATION_FAILED",
                        details={"field": arg, "reason": "multipart_object_required"},
                    )
                multipart_body, multipart_boundary = _encode_multipart(
                    dict(value), body_meta,
                )
            elif kind == "form":
                form_body = (
                    dict(value) if isinstance(value, dict)
                    else {"body": value}
                )
            elif kind == "raw":
                if isinstance(value, bytes):
                    raw_body = value
                elif isinstance(value, str):
                    raw_body = value.encode("utf-8")
                else:
                    raw_body = json.dumps(
                        value, ensure_ascii=False,
                    ).encode("utf-8")
                content_type = str(
                    body_meta.get("contentType") or "application/octet-stream"
                )
                headers.setdefault("Content-Type", content_type)
            else:
                json_body = value
    if multipart_body is not None:
        raw_body = multipart_body
        headers["Content-Type"] = (
            f"multipart/form-data; boundary={multipart_boundary}"
        )
    started = time.monotonic()
    try:
        if raw_body is not None:
            response = egress.pinned_http_request(
                method, url, body=raw_body, headers=headers,
                timeout=timeout_of(config), field="url",
                max_bytes=MAX_RESPONSE_BYTES,
                allow_private=bool(config.get("allowPrivateNetwork")),
            )
        elif form_body is not None:
            encoded = urllib.parse.urlencode(form_body, doseq=True).encode("utf-8")
            headers.setdefault(
                "Content-Type", "application/x-www-form-urlencoded",
            )
            response = egress.pinned_http_request(
                method, url, body=encoded, headers=headers,
                timeout=timeout_of(config), field="url",
                max_bytes=MAX_RESPONSE_BYTES,
                allow_private=bool(config.get("allowPrivateNetwork")),
            )
        else:
            response = egress.pinned_http_request(
                method, url, json_body=json_body, headers=headers,
                timeout=timeout_of(config), field="url",
                max_bytes=MAX_RESPONSE_BYTES,
                allow_private=bool(config.get("allowPrivateNetwork")),
            )
    except AppError as exc:
        raise _map_egress_error(exc) from exc
    except (TimeoutError, OSError, http.client.HTTPException, ValueError) as exc:
        raise AppError(
            "CONNECTOR_EXECUTION_FAILED",
            message=f"OpenAPI request failed: {exc}",
            details={"reason": "network_error"},
        ) from exc
    latency_ms = int((time.monotonic() - started) * 1000)
    text = response.body.decode("utf-8", errors="replace")
    content_type = str(response.headers.get("content-type") or "")
    if response.status >= 400:
        raise AppError(
            "CONNECTOR_EXECUTION_FAILED",
            message=f"OpenAPI endpoint returned HTTP {response.status}",
            details={
                "reason": "http_error",
                "statusCode": int(response.status),
                "response": text[:MAX_RESPONSE_CHARS],
            },
        )
    output: dict[str, Any] = {
        "ok": 200 <= response.status < 300,
        "statusCode": int(response.status),
        "method": method,
        "operationId": str(operation.get("operationId") or tool_name),
        "latencyMs": latency_ms,
        "contentType": content_type[:120],
        "response": text[:MAX_RESPONSE_CHARS],
        "truncated": response.truncated or len(text) > MAX_RESPONSE_CHARS,
    }
    if text and (
        "json" in content_type.lower()
        or text.lstrip().startswith(("{", "["))
    ):
        try:
            output["json"] = json.loads(text)
        except ValueError:
            pass
    return output


def spec_digest(spec: dict[str, Any]) -> str:
    canonical = json.dumps(
        spec, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        default=str,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


def new_instance_id() -> str:
    return "ci_" + secrets.token_hex(8)


__all__ = [
    "MAX_OPERATIONS",
    "MAX_RESPONSE_BYTES",
    "MAX_SPEC_BYTES",
    "SUPPORTED_METHODS",
    "auth_headers",
    "auth_query",
    "call_operation",
    "fetch_spec",
    "import_plan",
    "new_instance_id",
    "normalize_auth",
    "parse_spec_text",
    "spec_digest",
    "timeout_of",
    "validate_config",
]
