/**
 * 用户管理 page container: 9 Octop-style tabs. Users, roles, groups and
 * external identity mappings are real; the five login-method tabs are honest
 * "not integrated" panels until their backend ships. 配额 stays reachable
 * from the users toolbar.
 */

import { useAdminUsersT } from "@/lib/adminUsersI18n";
import { AdminNotIntegratedPanel } from "./AdminNotIntegratedPanel";
import { AdminGroupsPanel } from "./AdminGroupsPanel";
import { AdminQuotasTab } from "./AdminQuotasTab";
import { AdminRolesPanel } from "./AdminRolesPanel";
import { AdminSourceActorsPanel } from "./AdminSourceActorsPanel";
import { AdminUsersList } from "./AdminUsersList";
import type { UserView } from "./AdminUserTabs";
import styles from "./AdminUsers.module.css";

const PROVIDERS: Record<string, { title: string; description: string; points: string[] }> = {
  feishu: {
    title: "飞书登录",
    description:
      "飞书 OAuth 登录与账号绑定尚未接入；当前请使用用户名和密码登录。",
    points: [
      "配置飞书应用 App ID / Secret 与回调地址",
      "首次登录自动建号或绑定到已有账号",
      "按部门或邮箱域限制可登录范围",
    ],
  },
  wecom: {
    title: "企微登录",
    description:
      "企业微信登录与账号绑定尚未接入；当前请使用用户名和密码登录。",
    points: [
      "配置企业微信 CorpID / AgentId / Secret",
      "扫码登录与成员身份映射",
      "按部门限制可登录范围",
    ],
  },
  dingtalk: {
    title: "钉钉登录",
    description:
      "钉钉登录与账号绑定尚未接入；当前请使用用户名和密码登录。",
    points: [
      "配置钉钉应用 AppKey / AppSecret",
      "扫码登录与成员身份映射",
      "按部门限制可登录范围",
    ],
  },
  oidc: {
    title: "通用 OIDC",
    description:
      "标准 OIDC 单点登录尚未接入；当前请使用用户名和密码登录。",
    points: [
      "配置 Issuer / Client ID / Client Secret",
      "邮箱域白名单与自动建号策略",
      "默认角色与每次登录的角色同步",
    ],
  },
  ldap: {
    title: "LDAP",
    description:
      "LDAP / AD 目录登录尚未接入；当前请使用用户名和密码登录。",
    points: [
      "配置服务器地址、绑定 DN 与查询过滤器",
      "目录账号与本地账号的映射规则",
      "允许登录的目录组白名单",
    ],
  },
};

export function AdminUsersPage({
  sub,
  onSubChange,
  canWrite,
  onNotice,
  onError,
}: {
  sub: UserView;
  onSubChange: (next: UserView) => void;
  canWrite: boolean;
  onNotice: (message: string) => void;
  onError: (message: string) => void;
}) {
  const ct = useAdminUsersT();
  if (sub === "roles") {
    return <AdminRolesPanel onNotice={onNotice} onError={onError} />;
  }

  if (sub === "groups") {
    return (
      <AdminGroupsPanel
        canWrite={canWrite}
        onNotice={onNotice}
        onError={onError}
      />
    );
  }

  if (sub === "actors") {
    return (
      <AdminSourceActorsPanel
        canWrite={canWrite}
        onNotice={onNotice}
        onError={onError}
      />
    );
  }

  const provider = PROVIDERS[sub];
  if (provider) {
    return (
      <AdminNotIntegratedPanel
        title={provider.title}
        description={provider.description}
        points={provider.points}
      />
    );
  }

  if (sub === "quotas") {
    return (
      <div className={styles.page}>
        <button
          type="button"
          className={styles.quotaBack}
          data-testid="admin-quotas-back"
          onClick={() => onSubChange("users")}
        >
          ← {ct("返回用户管理")}
        </button>
        <AdminQuotasTab onNotice={onNotice} onError={onError} />
      </div>
    );
  }

  return (
    <AdminUsersList
      canWrite={canWrite}
      onNotice={onNotice}
      onError={onError}
      onOpenQuotas={() => onSubChange("quotas")}
    />
  );
}
