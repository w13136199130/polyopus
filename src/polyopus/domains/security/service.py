"""Security protection settings, persistence and runtime guards.

Settings are stored per tenant in ``security_settings``. Runtime helpers are
called by the worker gate (task approval overlay, sensitive file paths and
command argument rules) and by tool output redaction.
"""

from __future__ import annotations

import fnmatch
import hashlib
import json
import posixpath
import re
import sqlite3
import time
from pathlib import PurePosixPath
from typing import Any, cast

import yaml  # type: ignore[import-untyped]

from polyopus.kernel.tools.policy import Decision
from polyopus.platform.errors import AppError
from polyopus.platform.security import pii

TENANT = "default"
SENSITIVE_INFO_MODES = ("mask", "remove", "block", "hash")
COMMAND_GUARD_MODES = ("warn", "ask", "block")
SKILL_SCAN_MODES = ("warn", "block")

DEFAULT_SENSITIVE_PATHS: list[str] = [
    "/etc/**",
    "/root/**",
    "/var/run/**",
    "/home/*/.ssh/**",
    "/home/*/.aws/**",
    "**/.env",
    "**/id_rsa",
    "**/id_rsa.pub",
]

DEFAULT_COMMAND_RULES: list[dict[str, Any]] = [
    {
        "id": "TOOL_CMD_DANGEROUS_RM",
        "tools": ["*"],
        "params": ["command", "cmd"],
        "category": "command_injection",
        "severity": "HIGH",
        "patterns": [r"\brm\s+-[a-zA-Z]*[rf][a-zA-Z]*\b"],
        "description": "检测递归/强制删除命令（rm -rf）",
        "remediation": "确认目标路径后改为显式、小范围删除。",
    },
    {
        "id": "TOOL_CMD_RM_ROOT",
        "tools": ["*"],
        "params": ["command", "cmd"],
        "category": "command_injection",
        "severity": "CRITICAL",
        "patterns": [r"\brm\s+-[a-zA-Z]*[rf][a-zA-Z]*\s+(/|\*)", r"--no-preserve-root"],
        "description": "检测删除根目录或通配符的破坏性命令",
        "remediation": "立即阻断，禁止对根目录执行删除。",
    },
    {
        "id": "TOOL_CMD_FS_DESTRUCTION",
        "tools": ["*"],
        "params": ["command", "cmd"],
        "category": "resource_abuse",
        "severity": "CRITICAL",
        "patterns": [r"\bmkfs(\.[a-z0-9]+)?\b", r"\bdd\s+if=.*\bof=/dev/"],
        "description": "检测磁盘格式化或覆写设备命令",
        "remediation": "立即阻断，确认设备名且禁止在自动化中执行。",
    },
    {
        "id": "TOOL_CMD_FORK_BOMB",
        "tools": ["*"],
        "params": ["command", "cmd"],
        "category": "resource_abuse",
        "severity": "CRITICAL",
        "patterns": [r":\(\)\s*\{\s*:\s*\|\s*:\s*&\s*\}\s*;\s*:"],
        "description": "检测经典 fork bomb 进程炸弹",
        "remediation": "立即阻断，该命令会拖垮宿主机。",
    },
    {
        "id": "TOOL_CMD_PIPE_TO_SHELL",
        "tools": ["*"],
        "params": ["command", "cmd"],
        "category": "command_injection",
        "severity": "CRITICAL",
        "patterns": [r"\b(curl|wget)\b[^|\n]*\|\s*(ba|z)?sh\b"],
        "description": "检测下载后直接通过 shell 执行的管道命令",
        "remediation": "改为先下载、校验并人工检查内容后再执行。",
    },
    {
        "id": "TOOL_CMD_REVERSE_SHELL",
        "tools": ["*"],
        "params": ["command", "cmd"],
        "category": "command_injection",
        "severity": "CRITICAL",
        "patterns": [r"/dev/tcp/", r"\bnc\s+-[a-zA-Z]*e\b", r"\bbash\s+-i\s+>&"],
        "description": "检测反弹 shell 或未授权网络隧道",
        "remediation": "立即阻断并检查外联行为。",
    },
    {
        "id": "TOOL_CMD_SYSTEM_TAMPERING",
        "tools": ["*"],
        "params": ["command", "cmd"],
        "category": "privilege_escalation",
        "severity": "HIGH",
        "patterns": [r"\.ssh/authorized_keys\b", r"\bcrontab\s+-[er]\b", r"\bsudoers\b"],
        "description": "检测修改 SSH 密钥、计划任务或 sudo 权限",
        "remediation": "需要人工确认后再执行。",
    },
    {
        "id": "TOOL_CMD_UNSAFE_PERMISSIONS",
        "tools": ["*"],
        "params": ["command", "cmd"],
        "category": "privilege_escalation",
        "severity": "HIGH",
        "patterns": [r"\bchmod\s+(-[a-zA-Z]+\s+)*777\b", r"\bchmod\s+(-[a-zA-Z]+\s+)*\+s\b"],
        "description": "检测全局可写或设置 setuid 权限降级",
        "remediation": "改为最小权限并记录变更原因。",
    },
    {
        "id": "TOOL_CMD_OBFUSCATED_EXEC",
        "tools": ["*"],
        "params": ["command", "cmd"],
        "category": "obfuscation",
        "severity": "HIGH",
        "patterns": [r"\bbase64\s+(-d|--decode)\b[^\n|]*\|\s*(ba|z)?sh\b"],
        "description": "检测对 base64 编码内容解码后交给 shell 执行",
        "remediation": "先解码查看内容，再决定是否执行。",
    },
    {
        "id": "TOOL_CMD_SYSTEM_REBOOT",
        "tools": ["*"],
        "params": ["command", "cmd"],
        "category": "availability",
        "severity": "HIGH",
        "patterns": [r"\b(shutdown|reboot|halt|poweroff)\b"],
        "description": "检测关机或重启宿主系统的命令",
        "remediation": "需要人工确认并安排维护窗口。",
    },
]

DEFAULT_COMMAND_RULES_YAML = yaml.safe_dump(
    DEFAULT_COMMAND_RULES, allow_unicode=True, sort_keys=False,
    default_flow_style=False,
)

_SECRET_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("prefix", re.compile(r"\b(sk-[A-Za-z0-9_-]{8,})\b")),
    ("prefix", re.compile(r"\b(AKIA[0-9A-Z]{16})\b")),
    ("prefix", re.compile(r"\b(gh[pousr]_[A-Za-z0-9]{20,})\b")),
    ("prefix", re.compile(r"\b(xox[baprs]-[A-Za-z0-9-]{10,})\b")),
    ("prefix", re.compile(r"\b(AIza[0-9A-Za-z_-]{20,})\b")),
    ("prefix", re.compile(r"(?i)\b(Bearer\s+[A-Za-z0-9._-]{8,})\b")),
    ("keyvalue", re.compile(
        r"(?i)\b((?:api[_-]?key|access[_-]?token|secret|password|token)\s*[:=]\s*)([^\s\"',;}]+)"
    )),
    ("block", re.compile(
        r"-----BEGIN [A-Z ]+PRIVATE KEY-----.*?-----END [A-Z ]+PRIVATE KEY-----",
        re.S,
    )),
]


def _now() -> int:
    return int(time.time())


def _default_rules() -> list[dict[str, Any]]:
    return cast(list[dict[str, Any]], json.loads(DEFAULT_COMMAND_RULES_YAML))


def parse_command_rules(text: str) -> list[dict[str, Any]]:
    try:
        raw = yaml.safe_load(text) if text.strip() else []
    except yaml.YAMLError as exc:
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": "commandGuard.rulesYaml", "reason": f"yaml: {exc}"},
        ) from exc
    if isinstance(raw, dict):
        raw = raw.get("rules", [])
    if not isinstance(raw, list):
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": "commandGuard.rulesYaml", "reason": "list_required"},
        )
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for index, item in enumerate(raw):
        if not isinstance(item, dict):
            raise AppError("VALIDATION_FAILED", details={
                "field": f"commandGuard.rulesYaml[{index}]", "reason": "object",
            })
        rule_id = str(item.get("id") or "").strip()
        if not rule_id:
            raise AppError("VALIDATION_FAILED", details={
                "field": f"commandGuard.rulesYaml[{index}].id", "reason": "required",
            })
        if rule_id in seen:
            raise AppError("VALIDATION_FAILED", details={
                "field": f"commandGuard.rulesYaml[{index}].id",
                "reason": "duplicate",
            })
        seen.add(rule_id)
        raw_patterns = item.get("patterns")
        if not isinstance(raw_patterns, list) or not raw_patterns:
            raise AppError("VALIDATION_FAILED", details={
                "field": f"commandGuard.rulesYaml[{index}].patterns",
                "reason": "non_empty_list_required",
            })
        patterns: list[str] = []
        for pattern in raw_patterns:
            if not isinstance(pattern, str) or not pattern:
                raise AppError("VALIDATION_FAILED", details={
                    "field": f"commandGuard.rulesYaml[{index}].patterns",
                    "reason": "string_required",
                })
            try:
                re.compile(pattern)
            except re.error as exc:
                raise AppError("VALIDATION_FAILED", details={
                    "field": f"commandGuard.rulesYaml[{index}].patterns",
                    "reason": f"regex: {exc}",
                }) from exc
            patterns.append(pattern)
        tools = item.get("tools")
        if not isinstance(tools, list) or not tools:
            tools = ["*"]
        params = item.get("params")
        if not isinstance(params, list) or not params:
            params = ["command", "cmd"]
        severity = str(item.get("severity") or "HIGH").upper()
        if severity not in ("LOW", "MEDIUM", "HIGH", "CRITICAL"):
            raise AppError("VALIDATION_FAILED", details={
                "field": f"commandGuard.rulesYaml[{index}].severity",
                "reason": "invalid",
            })
        out.append({
            "id": rule_id,
            "tools": [str(value) for value in tools],
            "params": [str(value) for value in params],
            "category": str(item.get("category") or "general"),
            "severity": severity,
            "patterns": patterns,
            "description": str(item.get("description") or ""),
            "remediation": str(item.get("remediation") or ""),
        })
    return out


def _stored_config(conn: sqlite3.Connection, tenant_id: str) -> dict[str, Any]:
    row = conn.execute(
        "SELECT config_json FROM security_settings WHERE tenant_id = ?",
        (tenant_id,),
    ).fetchone()
    if row is None:
        return {}
    try:
        value = json.loads(str(row[0] or "{}"))
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def effective_config(conn: sqlite3.Connection, tenant_id: str = TENANT) -> dict[str, Any]:
    stored = _stored_config(conn, tenant_id)
    approval_raw = stored.get("toolApproval")
    approval_raw = approval_raw if isinstance(approval_raw, dict) else {}
    approval_tools = approval_raw.get("tools")
    file_raw = stored.get("fileAccess")
    file_raw = file_raw if isinstance(file_raw, dict) else {}
    paths_raw = file_raw.get("sensitivePaths")
    if isinstance(paths_raw, list):
        sensitive_paths = [str(item) for item in paths_raw if str(item).strip()]
    else:
        sensitive_paths = list(DEFAULT_SENSITIVE_PATHS)
    info_raw = stored.get("sensitiveInfo")
    info_raw = info_raw if isinstance(info_raw, dict) else {}
    info_mode = str(info_raw.get("mode") or "mask")
    if info_mode not in SENSITIVE_INFO_MODES:
        info_mode = "mask"
    guard_raw = stored.get("commandGuard")
    guard_raw = guard_raw if isinstance(guard_raw, dict) else {}
    guard_mode = str(guard_raw.get("mode") or "warn")
    if guard_mode not in COMMAND_GUARD_MODES:
        guard_mode = "warn"
    rules_yaml = guard_raw.get("rulesYaml")
    if not isinstance(rules_yaml, str) or not rules_yaml.strip():
        rules_yaml = DEFAULT_COMMAND_RULES_YAML
    skill_raw = stored.get("skillScan")
    skill_raw = skill_raw if isinstance(skill_raw, dict) else {}
    skill_mode = str(skill_raw.get("mode") or "warn")
    if skill_mode not in SKILL_SCAN_MODES:
        skill_mode = "warn"
    stored_explicit = bool(stored)
    return {
        "toolApproval": {
            "enabled": bool(approval_raw.get("enabled", True)),
            "tools": (
                [str(item) for item in approval_tools]
                if isinstance(approval_tools, list) else None
            ),
            "explicit": "toolApproval" in stored,
        },
        "fileAccess": {
            "enabled": bool(file_raw.get("enabled", True)),
            "sensitivePaths": sensitive_paths,
        },
        "sensitiveInfo": {
            "enabled": bool(info_raw.get("enabled", True)),
            "mode": info_mode,
        },
        "commandGuard": {
            "enabled": bool(guard_raw.get("enabled", True)),
            "mode": guard_mode,
            "rulesYaml": rules_yaml,
        },
        "skillScan": {"mode": skill_mode},
        "stored": stored_explicit,
    }


def recommended_tool_keys(tool_rows: list[dict[str, Any]]) -> list[str]:
    keys: list[str] = []
    for row in tool_rows:
        key = str(row.get("toolKey") or "")
        if not key:
            continue
        risk = str(row.get("risk") or "medium")
        side_effects = bool(row.get("sideEffects"))
        if risk in ("high", "critical") or side_effects:
            keys.append(key)
    return keys


def snapshot_config(
    conn: sqlite3.Connection, tenant_id: str, tool_rows: list[dict[str, Any]],
) -> dict[str, Any]:
    cfg = effective_config(conn, tenant_id)
    recommended = recommended_tool_keys(tool_rows)
    selected = (
        cfg["toolApproval"]["tools"]
        if cfg["toolApproval"]["tools"] is not None
        else recommended
    )
    rules = parse_command_rules(cfg["commandGuard"]["rulesYaml"])
    return {
        "toolApproval": {
            "enabled": cfg["toolApproval"]["enabled"],
            "tools": selected,
            "recommendedTools": recommended,
        },
        "fileAccess": cfg["fileAccess"],
        "sensitiveInfo": cfg["sensitiveInfo"],
        "commandGuard": {
            **cfg["commandGuard"],
            "rules": rules,
            "ruleCount": len(rules),
        },
        "skillScan": {
            **cfg["skillScan"],
            "supported": False,
            "effective": False,
            "reason": "skill_scan_not_integrated",
            "note": (
                "技能扫描器尚未接入，保存的模式不会执行扫描或阻断安装；"
                "该入口已从管理界面隐藏。"
            ),
        },
        "defaults": {
            "sensitivePaths": list(DEFAULT_SENSITIVE_PATHS),
            "commandRulesYaml": DEFAULT_COMMAND_RULES_YAML,
        },
    }


def _bool(value: Any, field: str) -> bool:
    if not isinstance(value, bool):
        raise AppError("VALIDATION_FAILED", details={"field": field, "reason": "boolean"})
    return value


def _str_list(value: Any, field: str, *, limit: int = 500) -> list[str]:
    if not isinstance(value, list):
        raise AppError("VALIDATION_FAILED", details={"field": field, "reason": "list"})
    out: list[str] = []
    for item in value:
        clean = str(item).strip()
        if not clean:
            continue
        if clean not in out:
            out.append(clean)
    if len(out) > limit:
        raise AppError("VALIDATION_FAILED", details={
            "field": field, "reason": "too_many", "limit": limit,
        })
    return out


def save_config(
    conn: sqlite3.Connection, *, tenant_id: str, payload: dict[str, Any], by: str,
) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise AppError("VALIDATION_FAILED", details={"field": "settings"})
    approval = payload.get("toolApproval")
    if not isinstance(approval, dict):
        raise AppError("VALIDATION_FAILED", details={"field": "toolApproval"})
    approval_enabled = _bool(approval.get("enabled", True), "toolApproval.enabled")
    approval_tools = _str_list(approval.get("tools", []), "toolApproval.tools")
    from polyopus.kernel.tools import POLICY_SPECS

    known = {
        str(row[0]) for row in conn.execute("SELECT tool_key FROM tools").fetchall()
    } | set(POLICY_SPECS)
    unknown = sorted(key for key in approval_tools if key not in known)
    if unknown:
        raise AppError("VALIDATION_FAILED", details={
            "field": "toolApproval.tools", "unknown": unknown[:20],
        })
    file_access = payload.get("fileAccess")
    if not isinstance(file_access, dict):
        raise AppError("VALIDATION_FAILED", details={"field": "fileAccess"})
    file_enabled = _bool(file_access.get("enabled", True), "fileAccess.enabled")
    paths = _str_list(
        file_access.get("sensitivePaths", []), "fileAccess.sensitivePaths", limit=200,
    )
    if any(len(item) > 500 for item in paths):
        raise AppError("VALIDATION_FAILED", details={
            "field": "fileAccess.sensitivePaths", "reason": "too_long",
        })
    sensitive_info = payload.get("sensitiveInfo")
    if not isinstance(sensitive_info, dict):
        raise AppError("VALIDATION_FAILED", details={"field": "sensitiveInfo"})
    info_enabled = _bool(
        sensitive_info.get("enabled", True), "sensitiveInfo.enabled",
    )
    info_mode = str(sensitive_info.get("mode") or "mask")
    if info_mode not in SENSITIVE_INFO_MODES:
        raise AppError("VALIDATION_FAILED", details={
            "field": "sensitiveInfo.mode", "allowed": list(SENSITIVE_INFO_MODES),
        })
    command_guard = payload.get("commandGuard")
    if not isinstance(command_guard, dict):
        raise AppError("VALIDATION_FAILED", details={"field": "commandGuard"})
    guard_enabled = _bool(
        command_guard.get("enabled", True), "commandGuard.enabled",
    )
    guard_mode = str(command_guard.get("mode") or "warn")
    if guard_mode not in COMMAND_GUARD_MODES:
        raise AppError("VALIDATION_FAILED", details={
            "field": "commandGuard.mode", "allowed": list(COMMAND_GUARD_MODES),
        })
    rules_yaml = str(command_guard.get("rulesYaml") or DEFAULT_COMMAND_RULES_YAML)
    if len(rules_yaml) > 60_000:
        raise AppError("VALIDATION_FAILED", details={
            "field": "commandGuard.rulesYaml", "reason": "too_long",
        })
    parse_command_rules(rules_yaml)
    skill_scan = payload.get("skillScan")
    if not isinstance(skill_scan, dict):
        raise AppError("VALIDATION_FAILED", details={"field": "skillScan"})
    skill_mode = str(skill_scan.get("mode") or "warn")
    if skill_mode not in SKILL_SCAN_MODES:
        raise AppError("VALIDATION_FAILED", details={
            "field": "skillScan.mode", "allowed": list(SKILL_SCAN_MODES),
        })
    config = {
        "toolApproval": {"enabled": approval_enabled, "tools": approval_tools},
        "fileAccess": {"enabled": file_enabled, "sensitivePaths": paths},
        "sensitiveInfo": {"enabled": info_enabled, "mode": info_mode},
        "commandGuard": {
            "enabled": guard_enabled,
            "mode": guard_mode,
            "rulesYaml": rules_yaml,
        },
        "skillScan": {"mode": skill_mode},
    }
    conn.execute(
        "INSERT INTO security_settings (tenant_id, config_json, updated_at, updated_by)"
        " VALUES (?, ?, ?, ?)"
        " ON CONFLICT(tenant_id) DO UPDATE SET config_json = excluded.config_json,"
        " updated_at = excluded.updated_at, updated_by = excluded.updated_by",
        (tenant_id, json.dumps(config, ensure_ascii=False), _now(), by),
    )
    conn.commit()
    return config


# ---- runtime guards -------------------------------------------------------


def policy_engine_options(conn: sqlite3.Connection, tenant_id: str = TENANT) -> dict[str, Any]:
    """Approval-list override for PolicyEngine from saved security settings.

    When the admin has saved tool approval settings, the selected list is the
    authoritative source of which tools pause for human approval. When the
    master switch is off, any policy `ask` is downgraded to `allow` (explicit
    deny still wins). Without saved settings the legacy policy rules apply.
    """
    stored = _stored_config(conn, tenant_id)
    raw = stored.get("toolApproval")
    if not isinstance(raw, dict):
        return {"approval_override": None}
    if not bool(raw.get("enabled", True)):
        return {"approval_override": frozenset()}
    tools = raw.get("tools")
    if isinstance(tools, list):
        return {"approval_override": frozenset(str(item) for item in tools)}
    return {"approval_override": None}


def _path_pattern_match(candidate: str, pattern: str) -> bool:
    raw = candidate.replace("\\", "/").strip()
    rel = raw[2:] if raw.startswith("./") else raw
    basename = PurePosixPath(rel).name
    if fnmatch.fnmatch(rel, pattern):
        return True
    if pattern.startswith("**/"):
        stripped = pattern[3:]
        if fnmatch.fnmatch(rel, stripped):
            return True
        if "/" not in stripped and fnmatch.fnmatch(basename, stripped):
            return True
    if "/" not in pattern and fnmatch.fnmatch(basename, pattern):
        return True
    return False


def sensitive_path_match(
    conn: sqlite3.Connection, tenant_id: str, tool_key: str,
    arguments: dict[str, Any], workspace: str | None = None,
) -> str | None:
    if not (tool_key.startswith("fs.") or tool_key in ("file.read", "file.write")):
        return None
    cfg = effective_config(conn, tenant_id)["fileAccess"]
    if not cfg["enabled"]:
        return None
    patterns = cfg["sensitivePaths"]
    candidates: list[str] = []
    for key in ("path", "from", "to", "fromPath", "toPath", "from_path",
                "to_path", "targetDir", "target_dir", "pattern"):
        value = arguments.get(key)
        if isinstance(value, str) and value.strip():
            candidates.append(value.strip())
    if not candidates:
        return None
    root = (workspace or "").replace("\\", "/").rstrip("/")
    for candidate in candidates:
        norm = candidate.replace("\\", "/")
        options = [norm]
        if root or not norm.startswith("/"):
            joined = posixpath.normpath(
                posixpath.join(root, norm) if root else norm
            )
            options.append(joined)
        for pattern in patterns:
            for option in options:
                if _path_pattern_match(option, pattern):
                    return str(pattern)
    return None


def command_guard_hit(
    conn: sqlite3.Connection, tenant_id: str, tool_key: str,
    arguments: dict[str, Any],
) -> dict[str, str] | None:
    guard = effective_config(conn, tenant_id)["commandGuard"]
    if not guard["enabled"]:
        return None
    try:
        rules = parse_command_rules(guard["rulesYaml"])
    except AppError:
        return None
    for rule in rules:
        tools = rule["tools"]
        if "*" not in tools and not any(
            fnmatch.fnmatch(tool_key, item) or item == tool_key for item in tools
        ):
            continue
        for param in rule["params"]:
            if param not in arguments:
                continue
            text = str(arguments.get(param) or "")
            if not text:
                continue
            for pattern in rule["patterns"]:
                try:
                    if re.search(pattern, text):
                        return {
                            "ruleId": rule["id"],
                            "severity": rule["severity"],
                            "description": rule["description"],
                            "mode": guard["mode"],
                        }
                except re.error:
                    continue
    return None


def apply_decision(
    conn: sqlite3.Connection, tenant_id: str, decision: Decision, *,
    tool_key: str, arguments: dict[str, Any], workspace: str | None = None,
) -> Decision:
    if decision.effect == "deny":
        return decision
    path_pattern = sensitive_path_match(
        conn, tenant_id, tool_key, arguments, workspace=workspace,
    )
    if path_pattern is not None:
        return Decision(
            "deny",
            (*decision.matched, f"path:{path_pattern}"),
            f"sensitive_path:{path_pattern}",
            decision.obligations,
        )
    hit = command_guard_hit(conn, tenant_id, tool_key, arguments)
    if hit is None:
        return decision
    if hit["mode"] == "block":
        return Decision(
            "deny",
            (*decision.matched, hit["ruleId"]),
            f"command_guard:{hit['ruleId']}",
            decision.obligations,
        )
    if hit["mode"] == "ask" and decision.effect == "allow":
        return Decision(
            "ask",
            (*decision.matched, hit["ruleId"]),
            f"command_guard:{hit['ruleId']}",
            decision.obligations,
        )
    if hit["mode"] == "warn":
        try:
            from polyopus.domains.audit import service as audit

            audit.record(
                conn, tenant_id=tenant_id, action="security.command_guard.warn",
                result="ok", actor_id="system", resource_type="tool",
                resource_id=tool_key,
                detail={"ruleId": hit["ruleId"], "severity": hit["severity"]},
            )
        except Exception:  # noqa: BLE001 - warning must never block execution
            pass
    return decision


# ---- API Key redaction ----------------------------------------------------


def _mask_secret(value: str) -> str:
    if len(value) <= 6:
        return "***"
    return f"{value[:3]}***{value[-2:]}"


def _replacement(kind: str, match: re.Match[str], mode: str) -> str:
    if kind == "keyvalue":
        prefix = match.group(1) if match.lastindex and match.lastindex >= 2 else ""
        value = match.group(2) if match.lastindex and match.lastindex >= 2 else match.group(0)
    else:
        prefix = ""
        value = match.group(1) if match.lastindex else match.group(0)
    if mode == "remove":
        return f"{prefix}[removed]"
    if mode == "hash":
        return f"{prefix}sha256:{hashlib.sha256(value.encode()).hexdigest()[:12]}"
    return f"{prefix}{_mask_secret(value)}"


def redact_text(text: str, mode: str) -> tuple[str, bool]:
    changed = False
    result = text
    for kind, pattern in _SECRET_PATTERNS:
        def repl(match: re.Match[str], _kind: str = kind) -> str:
            nonlocal changed
            changed = True
            return _replacement(_kind, match, mode)

        result = pattern.sub(repl, result)
    return result, changed


def redact_payload(value: Any, mode: str) -> tuple[Any, bool]:
    if isinstance(value, dict):
        changed = False
        out: dict[Any, Any] = {}
        for key, item in value.items():
            redacted, hit = redact_payload(item, mode)
            out[key] = redacted
            changed = changed or hit
        return out, changed
    if isinstance(value, list):
        changed = False
        items: list[Any] = []
        for item in value:
            redacted, hit = redact_payload(item, mode)
            items.append(redacted)
            changed = changed or hit
        return items, changed
    if isinstance(value, tuple):
        redacted, hit = redact_payload(list(value), mode)
        return tuple(redacted), hit
    if isinstance(value, str):
        redacted, hit = redact_text(value, mode)
        masked = pii.mask_pii(redacted)
        return masked, hit or masked != redacted
    return value, False


def redact_tool_output(
    conn: sqlite3.Connection, tenant_id: str, output: dict[str, Any],
) -> tuple[dict[str, Any], str]:
    """(redacted_output, mode_if_changed). mode is 'off' when unchanged."""
    cfg = effective_config(conn, tenant_id)["sensitiveInfo"]
    if not cfg["enabled"]:
        return output, "off"
    redacted, changed = redact_payload(output, cfg["mode"])
    if not changed:
        return output, "off"
    return (redacted if isinstance(redacted, dict) else output), cfg["mode"]


def redact_arguments_json(
    conn: sqlite3.Connection, tenant_id: str, arguments_json: str,
) -> str:
    cfg = effective_config(conn, tenant_id)["sensitiveInfo"]
    if not cfg["enabled"]:
        return arguments_json
    mode = "mask" if cfg["mode"] == "block" else cfg["mode"]
    text, _changed = redact_text(arguments_json, mode)
    return pii.mask_pii(text)
