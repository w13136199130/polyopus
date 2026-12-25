/** Labels, permission summaries and date helpers for the admin user page. */

import type { AdminUserRow, RoleRow } from "@/lib/api/wire";
import { getLocale, type Locale } from "@/lib/i18n";
import { adminUsersText } from "@/lib/adminUsersI18n";

export const ROLE_LABELS: Record<string, string> = {
  admin: "管理员",
  member: "成员",
  auditor: "只读审计",
};

export const ROLE_DESCRIPTIONS: Record<string, string> = {
  admin: "拥有全部权限，不受资源范围限制。",
  member: "可使用所有专家与工作区，无管理后台权限。",
  auditor: "仅查看审计日志、用量与只读列表。",
};

export const AVATAR_PRESETS = [
  "🧑‍💼", "👩‍💻", "🧑‍🔧", "👩‍🎨", "🧑‍🔬", "👨‍🏫",
  "🧑‍🍳", "👩‍⚕️", "🕵️", "🧑‍🚀", "🐱", "🐼",
] as const;

export function roleLabel(name: string, locale: Locale = getLocale()): string {
  return adminUsersText(ROLE_LABELS[name] ?? name, undefined, locale);
}

export function roleIsAdmin(role: string, roles: RoleRow[]): boolean {
  return role === "admin"
    || Boolean(roles.find((item) => item.name === role)?.permissions.includes("*"));
}

export function roleDescription(name: string, roles: RoleRow[]): string {
  const row = roles.find((role) => role.name === name);
  return adminUsersText(ROLE_DESCRIPTIONS[name] ?? row?.description ?? "自定义角色。");
}

export type PermissionKind = "menu" | "action";

/** Permission points grouped in the same order as the sidebar. */
export const PERMISSION_GROUPS: ReadonlyArray<{
  label: string;
  permissions: ReadonlyArray<readonly [string, string, PermissionKind]>;
}> = [
  {
    label: "对话",
    permissions: [
      ["chat:read", "对话菜单", "menu"],
      ["chat:write", "发送与管理", "action"],
    ],
  },
  {
    label: "任务",
    permissions: [
      ["ticket:read", "任务菜单", "menu"],
      ["ticket:write", "任务管理", "action"],
    ],
  },
  {
    label: "收件箱",
    permissions: [
      ["attention:read", "收件箱菜单", "menu"],
      ["attention:write", "审批与处理", "action"],
    ],
  },
  {
    label: "专家",
    permissions: [
      ["agent:read", "专家/技能包菜单", "menu"],
      ["agent:write", "专家管理", "action"],
      ["team:read", "团队查看", "action"],
      ["team:write", "团队管理", "action"],
    ],
  },
  {
    label: "自动化",
    permissions: [
      ["cron:read", "自动化菜单", "menu"],
      ["cron:write", "自动化管理", "action"],
    ],
  },
  {
    label: "Token 统计",
    permissions: [["usage:read", "用量菜单", "menu"]],
  },
  {
    label: "个性化",
    permissions: [
      ["settings:read", "个性化/设置菜单", "menu"],
      ["memory:read", "记忆查看", "action"],
      ["memory:write", "记忆管理", "action"],
      ["memory:export", "记忆导出", "action"],
      ["extension:read", "工具/插件查看", "action"],
      ["extension:write", "工具/插件管理", "action"],
    ],
  },
  {
    label: "通道",
    permissions: [
      ["channel:read", "通道菜单", "menu"],
      ["channel:write", "通道管理", "action"],
    ],
  },
  {
    label: "连接器",
    permissions: [
      ["connector:read", "连接器菜单", "menu"],
      ["connector:write", "连接器管理", "action"],
    ],
  },
  {
    label: "知识库",
    permissions: [
      ["knowledge:read", "知识库菜单", "menu"],
      ["knowledge:write", "知识库管理", "action"],
    ],
  },
  {
    label: "用户管理",
    permissions: [
      ["user:read", "用户管理菜单", "menu"],
      ["user:write", "用户管理操作", "action"],
      ["invite:read", "邀请查看", "action"],
      ["invite:write", "邀请管理", "action"],
      ["role:read", "角色管理菜单", "menu"],
    ],
  },
  {
    label: "模型 / 存储 / 插件 / 应用设置",
    permissions: [
      ["admin:write", "模型/存储/插件/应用设置", "menu"],
    ],
  },
  {
    label: "安全防护",
    permissions: [["audit:read", "审计与安全菜单", "menu"]],
  },
];

const PERMISSION_LABELS: Record<string, string> = Object.fromEntries(
  PERMISSION_GROUPS.flatMap((group) =>
    group.permissions.map(([key, label]) => [key, label])),
);

/** A write/action permission implies the menu read permission. */
export const PERMISSION_IMPLIED_READ: Record<string, string> = {
  "chat:write": "chat:read",
  "ticket:write": "ticket:read",
  "attention:write": "attention:read",
  "agent:write": "agent:read",
  "team:write": "team:read",
  "knowledge:write": "knowledge:read",
  "connector:write": "connector:read",
  "source:write": "source:read",
  "channel:write": "channel:read",
  "cron:write": "cron:read",
  "extension:write": "extension:read",
  "memory:write": "memory:read",
  "memory:export": "memory:read",
  "user:write": "user:read",
  "invite:write": "invite:read",
};

export const PERMISSION_DEPENDENT_WRITES: Record<string, string[]> =
  Object.entries(PERMISSION_IMPLIED_READ).reduce<Record<string, string[]>>(
    (acc, [write, read]) => {
      (acc[read] ??= []).push(write);
      return acc;
    },
    {},
  );

export function permissionLabel(key: string): string {
  return adminUsersText(PERMISSION_LABELS[key] ?? key);
}

export interface PermissionSummary {
  all: boolean;
  keys: string[];
}

/** Effective permissions: admin = *, pinned override, else role union. */
export function permissionSummary(
  user: AdminUserRow,
  roles: RoleRow[],
): PermissionSummary {
  const keys = new Set<string>();
  let all = false;
  for (const name of user.roles) {
    const role = roles.find((item) => item.name === name);
    if (role?.permissions.includes("*")) all = true;
  }
  if (all) return { all: true, keys: [] };
  if (user.permissionsOverride) {
    for (const permission of user.permissionsOverride) keys.add(permission);
    return { all: false, keys: [...keys].sort() };
  }
  for (const name of user.roles) {
    const role = roles.find((item) => item.name === name);
    if (!role) continue;
    for (const permission of role.permissions) {
      if (permission === "*") all = true;
      else keys.add(permission);
    }
  }
  return { all, keys: [...keys].sort() };
}

export function formatDateTime(ts: number | null | undefined): string {
  if (!ts) return "—";
  return new Date(ts * 1000).toLocaleString(getLocale() === "en-US" ? "en-US" : "zh-CN", {
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hour12: false,
  });
}

export function formatRelative(ts: number | null | undefined): string {
  if (!ts) return "—";
  const diff = Math.max(0, Date.now() - ts * 1000);
  const minutes = Math.floor(diff / 60_000);
  if (minutes < 1) return adminUsersText("刚刚");
  if (minutes < 60) return adminUsersText("{n} 分钟前", { n: minutes });
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return adminUsersText("{n} 小时前", { n: hours });
  const days = Math.floor(hours / 24);
  if (days < 30) return adminUsersText("{n} 天前", { n: days });
  return formatDateTime(ts);
}
