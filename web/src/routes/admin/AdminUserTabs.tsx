/** 用户管理 page tabs (Octop layout): 9 tabs, users as the queryless default. */

import { Tabs } from "@/components/ui";
import { useAdminUsersT } from "@/lib/adminUsersI18n";

export type UserSubTab =
  | "users"
  | "roles"
  | "groups"
  | "actors"
  | "feishu"
  | "wecom"
  | "dingtalk"
  | "oidc"
  | "ldap";

/** `quotas` is a secondary view reached from the users toolbar, not a tab. */
export type UserView = UserSubTab | "quotas";

const SUB_TABS: ReadonlyArray<{ key: UserSubTab; label: string }> = [
  { key: "users", label: "用户管理" },
  { key: "roles", label: "角色管理" },
  { key: "groups", label: "用户分组" },
  { key: "actors", label: "外部身份" },
  { key: "feishu", label: "飞书登录" },
  { key: "wecom", label: "企微登录" },
  { key: "dingtalk", label: "钉钉登录" },
  { key: "oidc", label: "通用OIDC" },
  { key: "ldap", label: "LDAP" },
];

export function parseUserSub(raw: string | null): UserView {
  if (raw === "quotas") return "quotas";
  const match = SUB_TABS.find((item) => item.key === raw);
  return match?.key ?? "users";
}

export function AdminUserTabs({
  value,
  onChange,
  canRoles,
}: {
  value: UserView;
  onChange: (next: UserView) => void;
  canRoles: boolean;
}) {
  // Quotas are a sub-view of 用户管理, so keep that tab highlighted.
  const ct = useAdminUsersT();
  const active: UserSubTab = value === "quotas" ? "users" : value;
  const items = SUB_TABS
    .filter((item) => item.key !== "roles" || canRoles)
    .map((item) => ({
      key: item.key,
      label: ct(item.label),
      testId: `admin-subtab-${item.key}`,
    }));
  return (
    <Tabs
      ariaLabel={ct("用户管理视图")}
      value={active}
      onChange={(key) => onChange(key as UserView)}
      items={items}
    />
  );
}
