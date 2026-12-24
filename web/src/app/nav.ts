/**
 * Navigation model (docs/04 §2.2, prototype v7): four groups / 21 entries.
 * Planned ("soon") entries are derived from contracts/capabilities.json via
 * the generated capabilities module; do not hand-maintain `soon: true`.
 *
 * Settings (/settings) is deliberately absent: the personal settings page is
 * reached from the account menu, exactly like prototype/app.js RAIL_GROUPS.
 */

import { PLANNED_ROUTES } from "@/lib/capabilities.gen";
import type { MessageKey } from "@/lib/i18n";

export type NavGroup = "main" | "setup" | "control" | "admin";

export interface NavItem {
  path: string;
  /** Query string appended to `path` (admin tabs, inbox bucket). */
  search?: string;
  label: string;
  i18nKey: MessageKey;
  icon: string;
  /** Which milestone ships the real page; placeholders say so in the UI. */
  milestone: "v0.5" | "v1.0" | "v1.1";
  group: NavGroup;
  /** Required permission for the nav entry; undefined = signed-in only. */
  permission?: string;
  /** Derived from the capability manifest: show a "规划中" tag. */
  soon?: boolean;
  /** Which attention counter this entry displays. */
  badge?: "inbox";
  /** Route match, including query-level tabs (admin/inbox). */
  match: (pathname: string, search: string) => boolean;
}

export const NAV_GROUPS: ReadonlyArray<{
  key: NavGroup;
  label: string;
  i18nKey?: MessageKey;
}> = [
  { key: "main", label: "" },
  { key: "setup", label: "设置", i18nKey: "nav.group.setup" },
  { key: "control", label: "控制", i18nKey: "nav.group.control" },
  { key: "admin", label: "管理", i18nKey: "nav.group.admin" },
];

const tabOf = (search: string) =>
  new URLSearchParams(search).get("tab") ?? "users";
const bucketOf = (search: string) => new URLSearchParams(search).get("bucket");

const under = (pathname: string, base: string) =>
  pathname === base || pathname.startsWith(`${base}/`);

const adminTab = (tab: string) => (pathname: string, search: string) =>
  pathname === "/admin" && tabOf(search) === tab;

function item(
  value: Omit<NavItem, "match" | "soon"> & { match?: NavItem["match"] },
): NavItem {
  return {
    ...value,
    soon: PLANNED_ROUTES.has(value.path) || undefined,
    match: value.match ?? ((pathname) => under(pathname, value.path)),
  };
}

/** Four groups, 21 entries, in prototype order (app.js RAIL_GROUPS). */
export const NAV_ITEMS: readonly NavItem[] = [
  item({
    path: "/chat",
    label: "对话",
    i18nKey: "nav.chat",
    icon: "chat",
    milestone: "v0.5",
    group: "main",
    permission: "chat:read",
  }),
  item({
    path: "/tasks",
    label: "任务",
    i18nKey: "nav.tasks",
    icon: "checks",
    milestone: "v0.5",
    group: "main",
    permission: "ticket:read",
    match: (pathname, search) =>
      under(pathname, "/tasks") && bucketOf(search) !== "attention",
  }),
  item({
    path: "/inbox",
    label: "收件箱",
    i18nKey: "nav.inbox",
    icon: "inbox",
    milestone: "v0.5",
    group: "main",
    permission: "attention:read",
    badge: "inbox",
    match: (pathname) => pathname === "/inbox",
  }),
  item({
    path: "/agents",
    label: "专家",
    i18nKey: "nav.agents",
    icon: "bot",
    milestone: "v1.0",
    group: "main",
    permission: "agent:read",
  }),
  item({
    path: "/automation",
    label: "自动化",
    i18nKey: "nav.automation",
    icon: "clock",
    milestone: "v1.0",
    group: "main",
    permission: "cron:read",
  }),
  item({
    path: "/usage",
    label: "Token 统计",
    i18nKey: "nav.usage",
    icon: "chart",
    milestone: "v0.5",
    group: "main",
    permission: "usage:read",
  }),

  item({
    path: "/personalization",
    label: "个性化",
    i18nKey: "nav.personalization",
    icon: "spark",
    milestone: "v1.1",
    group: "setup",
    permission: "settings:read",
  }),
  item({
    path: "/channels",
    label: "通道",
    i18nKey: "nav.channels",
    icon: "send",
    milestone: "v1.0",
    group: "setup",
    permission: "channel:read",
  }),
  item({
    path: "/connections",
    label: "连接器",
    i18nKey: "nav.connections",
    icon: "plug",
    milestone: "v0.5",
    group: "setup",
    permission: "connector:read",
  }),
  item({
    path: "/skills",
    label: "技能包",
    i18nKey: "nav.skills",
    icon: "package",
    milestone: "v1.0",
    group: "setup",
    permission: "agent:read",
  }),
  item({
    path: "/knowledge",
    label: "知识库",
    i18nKey: "nav.knowledge",
    icon: "book",
    milestone: "v1.0",
    group: "setup",
    permission: "knowledge:read",
  }),
  item({
    path: "/bridge",
    label: "云端协同",
    i18nKey: "nav.bridge",
    icon: "cloud",
    milestone: "v1.1",
    group: "setup",
  }),

  item({
    path: "/workbench",
    label: "工作台",
    i18nKey: "nav.workbench",
    icon: "monitor",
    milestone: "v1.1",
    group: "control",
  }),
  item({
    path: "/remote",
    label: "远程桌面",
    i18nKey: "nav.remote",
    icon: "terminal",
    milestone: "v1.1",
    group: "control",
  }),
  item({
    path: "/acp",
    label: "智能体协作",
    i18nKey: "nav.acp",
    icon: "cpu",
    milestone: "v1.1",
    group: "control",
  }),

  item({
    path: "/admin",
    search: "?tab=users",
    label: "用户管理",
    i18nKey: "nav.admin.users",
    icon: "users",
    milestone: "v1.0",
    group: "admin",
    permission: "user:read",
    match: adminTab("users"),
  }),
  item({
    path: "/admin",
    search: "?tab=models",
    label: "模型配置",
    i18nKey: "nav.admin.models",
    icon: "key",
    milestone: "v1.0",
    group: "admin",
    permission: "admin:write",
    match: adminTab("models"),
  }),
  item({
    path: "/admin",
    search: "?tab=storage",
    label: "存储管理",
    i18nKey: "nav.admin.storage",
    icon: "database",
    milestone: "v1.0",
    group: "admin",
    permission: "admin:write",
    match: adminTab("storage"),
  }),
  item({
    path: "/admin",
    search: "?tab=plugins",
    label: "插件管理",
    i18nKey: "nav.admin.plugins",
    icon: "puzzle",
    milestone: "v1.0",
    group: "admin",
    permission: "admin:write",
    match: adminTab("plugins"),
  }),
  item({
    path: "/admin",
    search: "?tab=security",
    label: "安全防护",
    i18nKey: "nav.admin.security",
    icon: "shield",
    milestone: "v1.0",
    group: "admin",
    permission: "audit:read",
    match: adminTab("security"),
  }),
  item({
    path: "/admin",
    search: "?tab=app",
    label: "应用设置",
    i18nKey: "nav.admin.app",
    icon: "sliders",
    milestone: "v1.0",
    group: "admin",
    permission: "admin:write",
    match: adminTab("app"),
  }),
];

/** Backwards-compatible slices used by tests and the command palette. */
export const NAV_PRIMARY = NAV_ITEMS.filter((entry) => entry.group !== "admin");
export const NAV_ADMIN = NAV_ITEMS.filter((entry) => entry.group === "admin");

export function navHref(entry: NavItem): string {
  return `${entry.path}${entry.search ?? ""}`;
}

export function isNavActive(
  entry: NavItem,
  pathname: string,
  search: string,
): boolean {
  return entry.match(pathname, search);
}
