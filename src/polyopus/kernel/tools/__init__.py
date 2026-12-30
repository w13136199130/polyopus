"""Kernel tool layer: specs, dispatch, policy gate."""

from collections.abc import Callable, Iterable, Mapping, Sequence
from pathlib import Path

from polyopus.kernel.models.gateway import ToolSpec
from polyopus.kernel.tools.agent_tools import AGENT_LIST_SPEC
from polyopus.kernel.tools.artifact_read import (
    ARTIFACT_READ_SPEC,
    artifact_read,
    execute_artifact_read,
)
from polyopus.kernel.tools.async_result import ASYNC_RESULT_SPEC
from polyopus.kernel.tools.cron_tools import (
    CRON_CREATE_SPEC,
    CRON_DELETE_SPEC,
    CRON_GET_SPEC,
    CRON_LIST_SPEC,
    CRON_RUN_NOW_SPEC,
    CRON_UPDATE_SPEC,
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
from polyopus.kernel.tools.knowledge_tools import KNOWLEDGE_SEARCH_SPEC
from polyopus.kernel.tools.memory_tools import (
    MEMORY_GET_SPEC,
    MEMORY_SAVE_SPEC,
    MEMORY_SEARCH_SPEC,
)
from polyopus.kernel.tools.plan_tools import PLAN_SUBMIT_SPEC, PLAN_SUBMIT_TOOL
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
from polyopus.kernel.tools.web_fetch import WEB_FETCH_SPEC
from polyopus.kernel.tools.web_search import WEB_SEARCH_SPEC

WebSearchHandler = Callable[..., ToolResult]
_DOMAIN_HANDLERS: dict[str, WebSearchHandler] = {}
_WEB_SEARCH_HANDLER: WebSearchHandler | None = None


def register_domain_handler(tool_key: str, handler: WebSearchHandler) -> None:
    """Domain layer injects a runner while keeping kernel free of IO imports."""
    _DOMAIN_HANDLERS[tool_key] = handler


def register_web_search_handler(handler: WebSearchHandler) -> None:
    """Backward-compatible entry point for the provider-backed search runner."""
    global _WEB_SEARCH_HANDLER
    _WEB_SEARCH_HANDLER = handler
    register_domain_handler(WEB_SEARCH_SPEC.name, handler)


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
    "web_fetch": WEB_FETCH_SPEC.name,
    "memory_search": MEMORY_SEARCH_SPEC.name,
    "memory_get": MEMORY_GET_SPEC.name,
    "memory_save": MEMORY_SAVE_SPEC.name,
    "knowledge_search": KNOWLEDGE_SEARCH_SPEC.name,
    "cron_list": CRON_LIST_SPEC.name,
    "cron_get": CRON_GET_SPEC.name,
    "cron_create": CRON_CREATE_SPEC.name,
    "cron_update": CRON_UPDATE_SPEC.name,
    "cron_delete": CRON_DELETE_SPEC.name,
    "cron_run_now": CRON_RUN_NOW_SPEC.name,
    "agent_list": AGENT_LIST_SPEC.name,
    "skill_read": SKILL_READ_TOOL,
    "artifact_read": ARTIFACT_READ_SPEC.name,
    "async_result": ASYNC_RESULT_SPEC.name,
    SUBAGENT_WIRE: SUBAGENT_TOOL,
    "plan_submit": PLAN_SUBMIT_SPEC.name,
}

# gateway specs (model-visible) keyed by internal name
GATEWAY_SPECS = {
    ARTIFACT_READ_SPEC.name: ARTIFACT_READ_SPEC,
    ASYNC_RESULT_SPEC.name: ASYNC_RESULT_SPEC,
    FS_LIST_SPEC.name: FS_LIST_SPEC,
    FS_READ_SPEC.name: FS_READ_SPEC,
    FS_WRITE_SPEC.name: FS_WRITE_SPEC,
    FS_EDIT_SPEC.name: FS_EDIT_SPEC,
    FS_GLOB_SPEC.name: FS_GLOB_SPEC,
    FS_GREP_SPEC.name: FS_GREP_SPEC,
    TIME_NOW_SPEC.name: TIME_NOW_SPEC,
    DEMO_SLEEP_SPEC.name: DEMO_SLEEP_SPEC,
    WEB_SEARCH_SPEC.name: WEB_SEARCH_SPEC,
    WEB_FETCH_SPEC.name: WEB_FETCH_SPEC,
    MEMORY_SEARCH_SPEC.name: MEMORY_SEARCH_SPEC,
    MEMORY_GET_SPEC.name: MEMORY_GET_SPEC,
    MEMORY_SAVE_SPEC.name: MEMORY_SAVE_SPEC,
    KNOWLEDGE_SEARCH_SPEC.name: KNOWLEDGE_SEARCH_SPEC,
    CRON_LIST_SPEC.name: CRON_LIST_SPEC,
    CRON_GET_SPEC.name: CRON_GET_SPEC,
    CRON_CREATE_SPEC.name: CRON_CREATE_SPEC,
    CRON_UPDATE_SPEC.name: CRON_UPDATE_SPEC,
    CRON_DELETE_SPEC.name: CRON_DELETE_SPEC,
    CRON_RUN_NOW_SPEC.name: CRON_RUN_NOW_SPEC,
    AGENT_LIST_SPEC.name: AGENT_LIST_SPEC,
    SKILL_READ_TOOL: SKILL_READ_SPEC,
    PLAN_SUBMIT_SPEC.name: PLAN_SUBMIT_SPEC,
}

# Tools backed by domain services/database or safe egress rather than the
# workspace filesystem. They stay available when a turn has no workspace.
NON_WORKSPACE_TOOLS = {
    ARTIFACT_READ_SPEC.name,
    ASYNC_RESULT_SPEC.name,
    WEB_SEARCH_SPEC.name,
    WEB_FETCH_SPEC.name,
    MEMORY_SEARCH_SPEC.name,
    MEMORY_GET_SPEC.name,
    MEMORY_SAVE_SPEC.name,
    KNOWLEDGE_SEARCH_SPEC.name,
    CRON_LIST_SPEC.name,
    CRON_GET_SPEC.name,
    CRON_CREATE_SPEC.name,
    CRON_UPDATE_SPEC.name,
    CRON_DELETE_SPEC.name,
    CRON_RUN_NOW_SPEC.name,
    AGENT_LIST_SPEC.name,
    PLAN_SUBMIT_TOOL,
}

# policy specs keyed by internal name (docs/09 §8.2 capability matrix).
# required_scope: write-class tools must be covered by mandate.scope (V05-12);
# read tools stay open — chat threads run read-only by convention.
POLICY_SPECS = {
    ARTIFACT_READ_SPEC.name: ToolPolicySpec(ARTIFACT_READ_SPEC.name, "low", False),
    ASYNC_RESULT_SPEC.name: ToolPolicySpec(ASYNC_RESULT_SPEC.name, "low", False),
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
    WEB_FETCH_SPEC.name: ToolPolicySpec(WEB_FETCH_SPEC.name, "low", False),
    MEMORY_SEARCH_SPEC.name: ToolPolicySpec(MEMORY_SEARCH_SPEC.name, "low", False),
    MEMORY_GET_SPEC.name: ToolPolicySpec(MEMORY_GET_SPEC.name, "low", False),
    MEMORY_SAVE_SPEC.name: ToolPolicySpec(MEMORY_SAVE_SPEC.name, "medium", True),
    KNOWLEDGE_SEARCH_SPEC.name: ToolPolicySpec(
        KNOWLEDGE_SEARCH_SPEC.name, "low", False
    ),
    CRON_LIST_SPEC.name: ToolPolicySpec(CRON_LIST_SPEC.name, "low", False),
    CRON_GET_SPEC.name: ToolPolicySpec(CRON_GET_SPEC.name, "low", False),
    CRON_CREATE_SPEC.name: ToolPolicySpec(CRON_CREATE_SPEC.name, "high", True),
    CRON_UPDATE_SPEC.name: ToolPolicySpec(CRON_UPDATE_SPEC.name, "high", True),
    CRON_DELETE_SPEC.name: ToolPolicySpec(CRON_DELETE_SPEC.name, "high", True),
    CRON_RUN_NOW_SPEC.name: ToolPolicySpec(CRON_RUN_NOW_SPEC.name, "high", True),
    AGENT_LIST_SPEC.name: ToolPolicySpec(AGENT_LIST_SPEC.name, "low", False),
    SKILL_READ_TOOL: ToolPolicySpec(SKILL_READ_TOOL, "low", False, source="skill"),
    # Delegation itself is read-only: the child only gets fs.read. It is only
    # advertised when the thread selected at least one published subagent.
    SUBAGENT_TOOL: ToolPolicySpec(SUBAGENT_TOOL, "low", False),
    PLAN_SUBMIT_TOOL: ToolPolicySpec(
        PLAN_SUBMIT_TOOL, "low", False, source="plan",
    ),
}

# P1-02: Plan mode may call read-only tools for evidence.  External egress
# (web.*), writes, paid tools, delegation and anything with side effects stay
# out; plan.submit is the only sanctioned plan-object write.
PLAN_READ_ONLY_TOOLS = {
    ARTIFACT_READ_SPEC.name,
    ASYNC_RESULT_SPEC.name,
    FS_LIST_SPEC.name,
    FS_READ_SPEC.name,
    FS_GLOB_SPEC.name,
    FS_GREP_SPEC.name,
    TIME_NOW_SPEC.name,
    MEMORY_SEARCH_SPEC.name,
    MEMORY_GET_SPEC.name,
    KNOWLEDGE_SEARCH_SPEC.name,
    CRON_LIST_SPEC.name,
    CRON_GET_SPEC.name,
    AGENT_LIST_SPEC.name,
    SKILL_READ_TOOL,
}


def register_tool_pack(
    *,
    specs: Sequence[ToolSpec],
    wire_names: Mapping[str, str],
    policies: Mapping[str, ToolPolicySpec],
    non_workspace: Iterable[str] = (),
    plan_readonly: Iterable[str] = (),
) -> tuple[str, ...]:
    """P1-10: add a domain-owned vertical tool pack without kernel edits.

    The kernel owns the generic registries; verticals declare their specs,
    wire aliases, policy and workspace/plan classification from their domain
    package.  Existing keys may not be silently redefined.
    """
    added: list[str] = []
    for spec in specs:
        key = spec.name
        if key in GATEWAY_SPECS and GATEWAY_SPECS[key] is not spec:
            raise ValueError(f"tool already registered: {key}")
        if key not in policies:
            raise ValueError(f"tool policy required: {key}")
        GATEWAY_SPECS[key] = spec
        POLICY_SPECS[key] = policies[key]
        added.append(key)
    WIRE_NAMES.update({
        str(wire): str(internal) for wire, internal in wire_names.items()
    })
    NON_WORKSPACE_TOOLS.update(str(key) for key in non_workspace)
    PLAN_READ_ONLY_TOOLS.update(str(key) for key in plan_readonly)
    return tuple(added)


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
    thread_id: str | None = None,
    owner_id: str | None = None,
    agent_id: str | None = None,
    user_id: str | None = None,
    allowed_kb_ids: Sequence[str] | None = None,
    memory_owner_ids: Sequence[str] | None = None,
    memory_enabled: bool = True,
    turn_id: str | None = None,
    run_id: str | None = None,
) -> ToolResult:
    """Execute one builtin tool by internal name (policy is checked by callers)."""
    handler = _DOMAIN_HANDLERS.get(internal)
    if handler is not None:
        return handler(
            root, arguments_json, conn=conn, tenant_id=tenant_id,
            thread_id=thread_id, owner_id=owner_id, agent_id=agent_id,
            user_id=user_id, allowed_kb_ids=allowed_kb_ids,
            memory_owner_ids=memory_owner_ids,
            memory_enabled=memory_enabled,
            turn_id=turn_id, run_id=run_id,
        )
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
        legacy = _WEB_SEARCH_HANDLER
        if legacy is None:
            raise ToolError("TOOL_CONTEXT", "web.search runner is not registered")
        return legacy(
            root, arguments_json, conn=conn, tenant_id=tenant_id,
        )
    raise ToolError("TOOL_NOT_FOUND", f"unknown builtin tool: {internal}")


__all__ = [
    "AGENT_LIST_SPEC",
    "ARTIFACT_READ_SPEC",
    "ASYNC_RESULT_SPEC",
    "CRON_CREATE_SPEC",
    "CRON_DELETE_SPEC",
    "CRON_GET_SPEC",
    "CRON_LIST_SPEC",
    "CRON_RUN_NOW_SPEC",
    "CRON_UPDATE_SPEC",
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
    "WEB_FETCH_SPEC",
    "WEB_SEARCH_SPEC",
    "KNOWLEDGE_SEARCH_SPEC",
    "MEMORY_GET_SPEC",
    "MEMORY_SAVE_SPEC",
    "MEMORY_SEARCH_SPEC",
    "Decision",
    "GATEWAY_SPECS",
    "NON_WORKSPACE_TOOLS",
    "POLICY_SPECS",
    "PLAN_READ_ONLY_TOOLS",
    "PLAN_SUBMIT_SPEC",
    "PLAN_SUBMIT_TOOL",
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
    "register_domain_handler",
    "register_tool_pack",
    "register_web_search_handler",
    "time_now",
]
