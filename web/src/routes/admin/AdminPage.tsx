/**
 * Admin console shell. Each sidebar entry is a standalone page (Octop layout):
 * there is no admin-level tab row and no overview page. `?tab=` still carries
 * the deep link so sidebar entries, the command palette and bookmarks work.
 * The 用户管理 page owns the 8 sub-tabs rendered under its header.
 */

import { useCallback, useEffect, type ReactNode } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { useSearchParams } from "react-router";
import { Button, useToast } from "@/components/ui";
import { PageShell } from "@/layouts/PageShell";
import { useCan } from "@/lib/auth/permissions";
import { AdminAppTab } from "./AdminAppTab";
import { AdminAuditTab } from "./AdminAuditTab";
import { AdminModelsTab } from "./AdminModelsTab";
import { AdminPluginsTab } from "./AdminPluginsTab";
import { AdminSecurityTab } from "./AdminSecurityTab";
import { AdminStorageTab } from "./AdminStorageTab";
import { AdminUserTabs, parseUserSub, type UserView } from "./AdminUserTabs";
import { AdminUsersPage } from "./AdminUsersPage";
import styles from "./AdminPage.module.css";

type Tab = "users" | "models" | "storage" | "plugins" | "security" | "app";

const META: Record<Tab, { title: string; subtitle: string }> = {
  users: {
    title: "用户管理",
    subtitle:
      "管理内置账号、角色、用户分组与外部身份映射；当前支持密码登录，OIDC / 飞书 / 企微 / 钉钉随 v1.1 接入。",
  },
  models: {
    title: "模型配置",
    subtitle: "配置对话、向量、生成、语音、决策和搜索所用的模型。",
  },
  storage: {
    title: "存储管理",
    subtitle: "配置可供专家使用的存储后端，如本地目录、对象存储、沙箱与数据库。",
  },
  plugins: {
    title: "插件管理",
    subtitle: "安装并管理服务端插件，各专家可在个性化中单独启用。",
  },
  security: {
    title: "安全防护",
    subtitle: "配置工具审批、命令防护、文件访问与敏感信息防护。",
  },
  app: {
    title: "应用设置",
    subtitle: "管理环境变量、备份、HTTPS 与系统更新。",
  },
};

export function AdminPage() {
  const queryClient = useQueryClient();
  const canAdmin = useCan("admin:write");
  const canUsers = useCan("user:read");
  const canAudit = useCan("audit:read");
  const canUserWrite = useCan("user:write");
  const canRoles = useCan("role:read");
  const canQuota = useCan("usage:read");

  const [params, setParams] = useSearchParams();

  const tabs: Array<[Tab, boolean]> = [
    ["users", canUsers],
    ["models", canAdmin],
    ["storage", canAdmin],
    ["plugins", canAdmin],
    ["security", canAdmin || canAudit],
    ["app", canAdmin],
  ];
  const visible = tabs.filter(([, allowed]) => allowed).map(([key]) => key);
  const requested = params.get("tab") as Tab | null;
  const tab: Tab = requested && visible.includes(requested)
    ? requested
    : (visible[0] ?? "users");
  // Normalize bare /admin and legacy ?tab=overview to the users page.
  useEffect(() => {
    if (requested === tab) return;
    const next = new URLSearchParams(params);
    next.set("tab", tab);
    setParams(next, { replace: true });
  }, [params, requested, setParams, tab]);

  const rawSub = parseUserSub(params.get("sub"));
  const userSub: UserView = (
    (rawSub === "roles" && !canRoles) || (rawSub === "quotas" && !canQuota)
  ) ? "users" : rawSub;
  const setUserSub = (next: UserView) => {
    const value = new URLSearchParams(params);
    if (next === "users") value.delete("sub");
    else value.set("sub", next);
    setParams(value, { replace: true });
  };

  const toast = useToast();
  const setNotice = useCallback(
    (message: string) => toast.success(message),
    [toast],
  );
  const setError = useCallback(
    (message: string) => toast.error(message),
    [toast],
  );

  const meta = tab === "security" && !canAdmin
    ? { title: "安全防护", subtitle: "审计日志只读；策略配置需要管理员权限。" }
    : META[tab];

  let actions: ReactNode = null;
  if (tab === "models" && (params.get("sub") ?? "chat") === "chat") {
    actions = (
      <Button
        size="sm"
        variant="outline"
        data-testid="provider-refresh"
        onClick={() => {
          void queryClient.invalidateQueries({ queryKey: ["admin-providers"] });
        }}
      >
        刷新
      </Button>
    );
  }

  return (
    <PageShell
      title={meta.title}
      subtitle={meta.subtitle}
      actions={actions}
      tabs={tab === "users" ? (
        <AdminUserTabs
          value={userSub}
          onChange={setUserSub}
          canRoles={canRoles}
        />
      ) : undefined}
    >
      <div className={styles.page}>
        {tab === "users" ? (
          <AdminUsersPage
            sub={userSub}
            onSubChange={setUserSub}
            canWrite={canUserWrite}
            onNotice={setNotice}
            onError={setError}
          />
        ) : null}
        {tab === "models" ? (
          <AdminModelsTab
            onNotice={setNotice}
            onError={setError}
          />
        ) : null}
        {tab === "storage" ? (
          <AdminStorageTab
            onNotice={setNotice}
            onError={setError}
          />
        ) : null}
        {tab === "plugins" ? (
          <AdminPluginsTab
            onNotice={setNotice}
            onError={setError}
          />
        ) : null}
        {tab === "security" ? (
          canAdmin ? (
            <AdminSecurityTab
              onNotice={setNotice}
              onError={setError}
            />
          ) : (
            <AdminAuditTab onNotice={setNotice} onError={setError} />
          )
        ) : null}
        {tab === "app" ? (
          <AdminAppTab onNotice={setNotice} onError={setError} />
        ) : null}
      </div>
    </PageShell>
  );
}
