"""Policy engine: allow/ask/deny with obligations, fail-closed (production port).

Ported from the S3 spike (docs/41 §3, promoted to tests) that verified the
semantics; this is the copy the engine actually runs. Kernel constraint:
stdlib only. Evaluation order per docs/02 §5.2: explicit rules by priority
desc, then defaults (critical -> deny, high/side-effects -> ask, else
allow). Any exception or deadline overrun denies — never allows.
"""

from __future__ import annotations

import time
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

type Effect = str  # "allow" | "ask" | "deny"

_RISK_RANK = {"low": 0, "medium": 1, "high": 2, "critical": 3}


@dataclass(frozen=True)
class ToolPolicySpec:
    tool_key: str
    risk: str  # low|medium|high|critical
    side_effects: bool
    source: str = "builtin"  # builtin|mcp|plugin|openapi|skill
    signed: bool = True
    # docs/09 §6.3: write-class tools must appear explicitly in mandate scope
    required_scope: str | None = None


@dataclass(frozen=True)
class Decision:
    effect: Effect
    matched: tuple[str, ...] = ()
    reason: str = ""
    obligations: tuple[str, ...] = ()


POLICY_ERROR = Decision("deny", (), "policy_error", ())
POLICY_TIMEOUT = Decision("deny", (), "policy_timeout", ())


def _risk_at_most(risk: str, ceiling: str) -> bool:
    """Fail closed: an unknown risk or ceiling never qualifies."""
    rank = _RISK_RANK.get(risk)
    limit = _RISK_RANK.get(ceiling)
    return rank is not None and limit is not None and rank <= limit


@dataclass
class Rule:
    rid: str
    priority: int
    when: dict[str, Any]  # {tool|tools, risk, args_prefix, source}
    effect: Effect
    # G-CAP-02: policy obligations such as "cache_ttl=30",
    # "rate_limit_per_minute=10", "max_cost_micros=500",
    # "tool_cost_cap_micros=10000". Obligations are carried on the Decision so
    # the execution runtime can enforce them without re-evaluating rules.
    obligations: tuple[str, ...] = ()

    def matches(self, tool: ToolPolicySpec, args: dict[str, Any]) -> bool:
        w = self.when
        if "tool" in w and w["tool"] != tool.tool_key:
            return False
        if "tools" in w and tool.tool_key not in w["tools"]:
            return False
        if "risk" in w and w["risk"] != tool.risk:
            return False
        if "source" in w and w["source"] != tool.source:
            return False
        if "args_prefix" in w:
            for key, prefix in w["args_prefix"].items():
                if not str(args.get(key, "")).startswith(prefix):
                    return False
        return True


class PolicyEngine:
    def __init__(
        self,
        rules: list[Rule],
        deadline_ms: int = 50,
        *,
        auto_approve: Iterable[str] = (),
        auto_approve_max_risk: str = "high",
        approval_override: Iterable[str] | None = None,
    ) -> None:
        self.rules = sorted(rules, key=lambda r: -r.priority)
        self.deadline_ms = deadline_ms
        # V05-16: source-scoped auto-approve. Only an `ask` can be upgraded —
        # an explicit `deny` always wins (fail-closed). The tool must be
        # listed by name AND its risk must not exceed the source's ceiling.
        self.auto_approve = frozenset(auto_approve)
        self.auto_approve_max_risk = auto_approve_max_risk
        # Security settings page override: when saved, this list is the
        # authoritative set of tools pausing for human approval. None keeps
        # the legacy rule-driven behaviour.
        self.approval_override = (
            None if approval_override is None
            else frozenset(str(item) for item in approval_override)
        )
        self.decisions: list[Decision] = []

    def evaluate(self, tool: ToolPolicySpec, args: dict[str, Any]) -> Decision:
        started = time.perf_counter()
        try:
            decision = self._evaluate(tool, args)
        except Exception:  # noqa: BLE001 — bad rule/DSL/timeout input: deny
            decision = POLICY_ERROR
        if (time.perf_counter() - started) * 1000 > self.deadline_ms:
            decision = POLICY_TIMEOUT
        self.decisions.append(decision)
        return decision

    def _apply_approval_override(
        self, tool: ToolPolicySpec, decision: Decision,
    ) -> Decision:
        if self.approval_override is None or decision.effect == "deny":
            return decision
        if tool.tool_key in self.approval_override:
            if decision.effect == "ask":
                return decision
            return Decision(
                "ask",
                decision.matched or ("security:tool_approval",),
                f"approval required: {tool.tool_key}",
                decision.obligations,
            )
        if decision.effect == "ask":
            return Decision(
                "allow", decision.matched, "not in approval list",
                decision.obligations,
            )
        return decision

    def _evaluate(self, tool: ToolPolicySpec, args: dict[str, Any]) -> Decision:
        for rule in self.rules:
            if rule.matches(tool, args):
                decision = self._apply_approval_override(
                    tool, Decision(
                        rule.effect, (rule.rid,), f"rule {rule.rid}",
                        tuple(getattr(rule, "obligations", ()) or ()),
                    ),
                )
                return self._maybe_auto_approve(tool, decision)
        decision = self._apply_approval_override(tool, self._default(tool))
        return self._maybe_auto_approve(tool, decision)

    def _maybe_auto_approve(
        self, tool: ToolPolicySpec, decision: Decision
    ) -> Decision:
        if (
            decision.effect == "ask"
            and tool.tool_key in self.auto_approve
            and _risk_at_most(tool.risk, self.auto_approve_max_risk)
        ):
            return Decision("allow", decision.matched,
                            f"auto_approved: {tool.tool_key}",
                            decision.obligations)
        return decision

    @staticmethod
    def _default(tool: ToolPolicySpec) -> Decision:
        if tool.risk == "critical":
            return Decision("deny", (), "critical by default")
        if tool.source == "plugin" and not tool.signed:
            return Decision("ask", (), "unsigned plugin")
        if tool.risk == "high" or tool.side_effects:
            return Decision("ask", (), "write/high risk needs approval")
        return Decision("allow", (), "read-only by default")


def default_rules() -> list[Rule]:
    return [
        Rule("r-deny-rm", 100, {"tool": "shell.exec",
                                "args_prefix": {"cmd": "rm -rf /"}}, "deny"),
        Rule("r-allow-read", 50, {"tools": ["fs.read", "http.get"]}, "allow"),
        Rule("r-ask-write", 40, {"risk": "high"}, "ask"),
    ]


@dataclass
class ToolRuntime:
    """Execution-time gate (ADR-011): invoke() re-evaluates regardless of
    where the call came from; approved claims still pass through policy."""

    engine: PolicyEngine
    executed: list[str] = field(default_factory=list)
    denied: list[str] = field(default_factory=list)
    asked: list[str] = field(default_factory=list)

    def check(self, tool: ToolPolicySpec, args: dict[str, Any]) -> Decision:
        decision = self.engine.evaluate(tool, args)
        if decision.effect == "allow":
            self.executed.append(tool.tool_key)
        elif decision.effect == "ask":
            self.asked.append(tool.tool_key)
        else:
            self.denied.append(tool.tool_key)
        return decision
