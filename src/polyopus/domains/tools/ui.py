"""FE-2: tool UI renderer contract (host-facing, fail-closed).

A tool result may carry an optional ``ui`` descriptor for a custom frontend
card. The descriptor is host-versioned (``api_version``), bounded and
normalised before it reaches events/clients; malformed descriptors are
dropped so the frontend falls back to the default JSON card instead of
mounting an unknown renderer.

Legacy descriptors used ``version`` for the host contract (docs/04 §7); it
is accepted as an alias only when ``api_version`` is absent. When both are
present, ``version`` is preserved as the renderer's own version.
"""

from __future__ import annotations

import json
import re
from typing import Any

TOOL_UI_API_VERSION = 1
MAX_TOOL_UI_PROPS_BYTES = 64 * 1024
_RENDERER_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")


def _api_version(raw: dict[str, Any]) -> int | None:
    value = raw.get("api_version", raw.get("apiVersion"))
    if value is None and "version" in raw:
        value = raw.get("version")
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def normalize_tool_ui(raw: object) -> dict[str, Any] | None:
    """Return a canonical ``{api_version, renderer, props[, version]}`` or None."""
    if not isinstance(raw, dict):
        return None
    api_version = _api_version(raw)
    if api_version != TOOL_UI_API_VERSION:
        return None
    renderer = raw.get("renderer")
    if not isinstance(renderer, str) or not _RENDERER_ID.match(renderer):
        return None
    props = raw.get("props", {})
    if not isinstance(props, dict):
        return None
    try:
        encoded = json.dumps(props, ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError):
        return None
    if len(encoded.encode("utf-8")) > MAX_TOOL_UI_PROPS_BYTES:
        return None
    normalized: dict[str, Any] = {
        "api_version": TOOL_UI_API_VERSION,
        "renderer": renderer,
        "props": props,
    }
    if "api_version" in raw or "apiVersion" in raw:
        version = raw.get("version")
        if (
            isinstance(version, int)
            and not isinstance(version, bool)
            and version >= 0
        ):
            normalized["version"] = version
    return normalized


def apply_ui_contract(output: dict[str, Any]) -> dict[str, Any]:
    """Normalise/remove ``output.ui`` without mutating valid non-UI results."""
    if "ui" not in output:
        return output
    result = dict(output)
    normalized = normalize_tool_ui(result.get("ui"))
    if normalized is None:
        result.pop("ui", None)
    else:
        result["ui"] = normalized
    return result


__all__ = [
    "MAX_TOOL_UI_PROPS_BYTES",
    "TOOL_UI_API_VERSION",
    "apply_ui_contract",
    "normalize_tool_ui",
]
