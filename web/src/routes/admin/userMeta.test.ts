import { describe, expect, it } from "vitest";
import type { AdminUserRow, RoleRow } from "@/lib/api/wire";
import { parseUserSub } from "./AdminUserTabs";
import { formatRelative, permissionSummary, roleLabel } from "./userMeta";

const roles: RoleRow[] = [
  {
    id: "rl_admin", name: "admin", description: null, builtin: true,
    permissions: ["*"], userCount: 1,
    maxAgents: null, monthlyTokenLimit: null,
    allowedBackendTypes: [], storageRoots: [],
  },
  {
    id: "rl_ops", name: "ops", description: "自定义", builtin: false,
    permissions: ["chat:read", "ticket:read"], userCount: 2,
    maxAgents: null, monthlyTokenLimit: null,
    allowedBackendTypes: [], storageRoots: [],
  },
];

function user(overrides: Partial<AdminUserRow>): AdminUserRow {
  return {
    id: "us_1", userId: "us_1", username: "alice", displayName: "Alice",
    email: null, tenantId: "default", status: "active", isOwner: false,
    roles: ["member"], role: "member", avatarEmoji: null, avatarDataUrl: null,
    permissionsOverride: null, maxAgents: null, defaultAgentId: null,
    hasPassword: true, mfaEnabled: false, agentCount: 0,
    loginFailedAttempts: 0, loginLockedUntil: null, createdAt: 1,
    lastLoginAt: null,
    ...overrides,
  };
}

describe("admin user metadata", () => {
  it("summarizes admin and custom role permissions", () => {
    expect(permissionSummary(user({ roles: ["admin"], role: "admin" }), roles).all)
      .toBe(true);
    const summary = permissionSummary(user({ roles: ["ops"], role: "ops" }), roles);
    expect(summary.all).toBe(false);
    expect(summary.keys).toEqual(["chat:read", "ticket:read"]);
  });

  it("prefers a pinned per-user permission override", () => {
    const summary = permissionSummary(user({
      roles: ["ops"], role: "ops",
      permissionsOverride: ["usage:read", "chat:read"],
    }), roles);
    expect(summary.all).toBe(false);
    expect(summary.keys).toEqual(["chat:read", "usage:read"]);
  });

  it("falls back to the raw role name for custom roles", () => {
    expect(roleLabel("ops")).toBe("ops");
    expect(roleLabel("auditor")).toBe("只读审计");
  });

  it("parses user sub tabs and the quota view", () => {
    expect(parseUserSub(null)).toBe("users");
    expect(parseUserSub("roles")).toBe("roles");
    expect(parseUserSub("quotas")).toBe("quotas");
    expect(parseUserSub("actors")).toBe("actors");
    expect(parseUserSub("unknown")).toBe("users");
  });

  it("formats recent login times relatively", () => {
    const now = Math.floor(Date.now() / 1000);
    expect(formatRelative(now - 90)).toMatch(/分钟前/);
    expect(formatRelative(null)).toBe("—");
  });
});
