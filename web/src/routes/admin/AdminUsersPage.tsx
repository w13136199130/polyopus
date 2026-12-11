/**
 * 用户管理 page container: 8 Octop-style tabs. Users and roles are real;
 * groups and the five login-method tabs are honest "not integrated" panels
 * until their backend ships. 配额 stays reachable from the users toolbar.
 */

import { AdminNotIntegratedPanel } from "./AdminNotIntegratedPanel";
import { AdminQuotasTab } from "./AdminQuotasTab";
import { AdminRolesPanel } from "./AdminRolesPanel";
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
  if (sub === "roles") {
    return <AdminRolesPanel onNotice={onNotice} onError={onError} />;
  }

  if (sub === "groups") {
    return (
      <AdminNotIntegratedPanel
        title="用户分组"
        description="用户分组尚未接入：分组用于限制谁能看到资源，不授予编辑权。停用后本组授权暂时失效，重新启用后恢复。"
        points={[
          "创建分组并维护成员",
          "按分组授权连接器、存储、模型、插件、技能包、知识库与专家",
          "当前可用角色控制管理权限，用专家可见范围控制使用范围",
        ]}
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
          ← 返回用户管理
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
