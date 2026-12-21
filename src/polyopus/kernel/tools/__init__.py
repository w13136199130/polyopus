"""Kernel tool layer: specs, dispatch, policy gate."""

from collections.abc import Callable
from pathlib import Path

from polyopus.kernel.tools.artifact_read import (
    ARTIFACT_READ_SPEC,
    artifact_read,
    execute_artifact_read,
)
from polyopus.kernel.tools.demo_sleep import DEMO_SLEEP_SPEC, execute_demo_sleep
from polyopus.kernel.tools.fs_edit import FS_EDIT_SPEC, execute_fs_edit, fs_edit
from polyopus.kernel.tools.fs_glob import FS_GLOB_SPEC, execute_fs_glob, fs_glob
from polyopus.kernel.tools.fs_grep import FS_GREP_SPEC, execute_fs_grep, fs_grep
from polyopus.kernel.tools.fs_list import FS_LIST_SPEC, execute_fs_list, fs_list
from polyopus.kernel.tools.fs_read import (
    FS_READ_SPEC,
    ToolError,
    ToolResult,
    execute_fs_read,
    fs_read,
)
from polyopus.kernel.tools.fs_write import FS_WRITE_SPEC, execute_fs_write, fs_write
from polyopus.kernel.tools.policy import (
    Decision,
    PolicyEngine,
    Rule,
    ToolPolicySpec,
    ToolRuntime,
    default_rules,
)
from polyopus.kernel.tools.skill_read import SKILL_READ_SPEC, SKILL_READ_TOOL
from polyopus.kernel.tools.subagent import (
    SUBAGENT_SPEC,
    SUBAGENT_TOOL,
    SUBAGENT_WIRE,
)
from polyopus.kernel.tools.time_now import TIME_NOW_SPEC, execute_time_now, time_now
from polyopus.kernel.tools.web_search import WEB_SEARCH_SPEC

WebSearchHandler = Callable[..., ToolResult]
_WEB_SEARCH_HANDLER: WebSearchHandler | None = None


def register_web_search_handler(handler: WebSearchHandler) -> None:
    """Domain layer injects the provider-backed runner (keeps kernel pure)."""
    global _WEB_SEARCH_HANDLER
    _WEB_SEARCH_HANDLER = handler

WIRE_NAMES = {
    "fs_read": FS_READ_SPEC.name,
    "fs_write": FS_WRITE_SPEC.name,
    "fs_list": FS_LIST_SPEC.name,
    "fs_edit": FS_EDIT_SPEC.name,
    "fs_glob": FS_GLOB_SPEC.name,
    "fs_grep": FS_GREP_SPEC.name,
    "time_now": TIME_NOW_SPEC.name,
    "demo_sleep": DEMO_SLEEP_SPEC.name,
    "web_search": WEB_SEARCH_SPEC.name,
    "skill_read": SKILL_READ_TOOL,
    "artifact_read": ARTIFACT_READ_SPEC.name,
    SUBAGENT_WIRE: SUBAGENT_TOOL,
}

# gateway specs (model-visible) keyed by internal name
GATEWAY_SPECS = {
    ARTIFACT_READ_SPEC.name: ARTIFACT_READ_SPEC,
    FS_LIST_SPEC.name: FS_LIST_SPEC,
    FS_READ_SPEC.name: FS_READ_SPEC,
    FS_WRITE_SPEC.name: FS_WRITE_SPEC,
    FS_EDIT_SPEC.name: FS_EDIT_SPEC,
    FS_GLOB_SPEC.name: FS_GLOB_SPEC,
    FS_GREP_SPEC.name: FS_GREP_SPEC,
    TIME_NOW_SPEC.name: TIME_NOW_SPEC,
    DEMO_SLEEP_SPEC.name: DEMO_SLEEP_SPEC,
    WEB_SEARCH_SPEC.name: WEB_SEARCH_SPEC,
    SKILL_READ_TOOL: SKILL_READ_SPEC,
}

# policy specs keyed by internal name (docs/09 §8.2 capability matrix).
# required_scope: write-class tools must be covered by mandate.scope (V05-12);
# read tools stay open — chat threads run read-only by convention.
POLICY_SPECS = {
    ARTIFACT_READ_SPEC.name: ToolPolicySpec(ARTIFACT_READ_SPEC.name, "low", False),
    FS_LIST_SPEC.name: ToolPolicySpec(FS_LIST_SPEC.name, "low", False),
    FS_READ_SPEC.name: ToolPolicySpec(FS_READ_SPEC.name, "low", False),
    FS_WRITE_SPEC.name: ToolPolicySpec(
        FS_WRITE_SPEC.name, "high", True, required_scope="fs:write"
    ),
    FS_EDIT_SPEC.name: ToolPolicySpec(
        FS_EDIT_SPEC.name, "high", True, required_scope="fs:write"
    ),
    FS_GLOB_SPEC.name: ToolPolicySpec(FS_GLOB_SPEC.name, "low", False),
    FS_GREP_SPEC.name: ToolPolicySpec(FS_GREP_SPEC.name, "low", False),
    TIME_NOW_SPEC.name: ToolPolicySpec(TIME_NOW_SPEC.name, "low", False),
    DEMO_SLEEP_SPEC.name: ToolPolicySpec(DEMO_SLEEP_SPEC.name, "low", False),
    WEB_SEARCH_SPEC.name: ToolPolicySpec(WEB_SEARCH_SPEC.name, "low", False),
    SKILL_READ_TOOL: ToolPolicySpec(SKILL_READ_TOOL, "low", False, source="skill"),
    # Delegation itself is read-only: the child only gets fs.read. It is only
    # advertised when the thread selected at least one published subagent.
    SUBAGENT_TOOL: ToolPolicySpec(SUBAGENT_TOOL, "low", False),
}


def internal_name(wire_name: str) -> str:
    """Map a provider wire name back to the internal tool name."""
    return WIRE_NAMES.get(wire_name, wire_name)


def dispatch(
    internal: str,
    root: Path,
    arguments_json: str,
    *,
    conn: object | None = None,
    tenant_id: str = "default",
) -> ToolResult:
    """Execute one builtin tool by internal name (policy is checked by callers)."""
    if internal == ARTIFACT_READ_SPEC.name:
        return execute_artifact_read(
            root, arguments_json, conn=conn, tenant_id=tenant_id,
        )
    if internal == FS_LIST_SPEC.name:
        return execute_fs_list(root, arguments_json)
    if internal == FS_READ_SPEC.name:
        return execute_fs_read(root, arguments_json)
    if internal == FS_WRITE_SPEC.name:
        return execute_fs_write(root, arguments_json)
    if internal == FS_EDIT_SPEC.name:
        return execute_fs_edit(root, arguments_json)
    if internal == FS_GLOB_SPEC.name:
        return execute_fs_glob(root, arguments_json)
    if internal == FS_GREP_SPEC.name:
        return execute_fs_grep(root, arguments_json)
    if internal == TIME_NOW_SPEC.name:
        return execute_time_now(root, arguments_json)
    if internal == DEMO_SLEEP_SPEC.name:
        return execute_demo_sleep(root, arguments_json)
    if internal == WEB_SEARCH_SPEC.name:
        handler = _WEB_SEARCH_HANDLER
        if handler is None:
            raise ToolError("TOOL_CONTEXT", "web.search runner is not registered")
        return handler(
            root, arguments_json, conn=conn, tenant_id=tenant_id,
        )
    raise ToolError("TOOL_NOT_FOUND", f"unknown builtin tool: {internal}")


__all__ = [
    "ARTIFACT_READ_SPEC",
    "DEMO_SLEEP_SPEC",
    "FS_EDIT_SPEC",
    "FS_GLOB_SPEC",
    "FS_GREP_SPEC",
    "FS_LIST_SPEC",
    "FS_READ_SPEC",
    "SKILL_READ_SPEC",
    "SKILL_READ_TOOL",
    "FS_WRITE_SPEC",
    "TIME_NOW_SPEC",
    "WEB_SEARCH_SPEC",
    "Decision",
    "GATEWAY_SPECS",
    "POLICY_SPECS",
    "PolicyEngine",
    "Rule",
    "SUBAGENT_SPEC",
    "SUBAGENT_TOOL",
    "SUBAGENT_WIRE",
    "ToolError",
    "ToolPolicySpec",
    "ToolResult",
    "ToolRuntime",
    "default_rules",
    "artifact_read",
    "dispatch",
    "execute_artifact_read",
    "execute_demo_sleep",
    "execute_fs_edit",
    "execute_fs_glob",
    "execute_fs_grep",
    "execute_fs_list",
    "execute_fs_read",
    "execute_fs_write",
    "execute_time_now",
    "fs_edit",
    "fs_glob",
    "fs_grep",
    "fs_list",
    "fs_read",
    "fs_write",
    "internal_name",
    "register_web_search_handler",
    "time_now",
]
