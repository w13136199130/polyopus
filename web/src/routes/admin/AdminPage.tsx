/**
 * Admin console shell. Each sidebar entry is a standalone page (Octop layout):
 * there is no admin-level tab row and no overview page. `?tab=` still carries
 * the deep link so sidebar entries, the command palette and bookmarks work.
 * The 用户管理 page owns the 8 sub-tabs rendered under its header.
 */

import { useCallback, useEffect, useState, type ReactNode } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { useNavigate, useSearchParams } from "react-router";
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
      "管理内置账号、角色与用户分组；当前支持密码登录，OIDC / 飞书 / 企微 / 钉钉随 v1.1 接入。",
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
    subtitle: "服务器插件的安装、启停与权限。",
  },
  security: {
    title: "安全防护",
    subtitle: "配置工具审批、文件访问、敏感信息、命令防护与技能扫描。",
  },
  app: {
    title: "应用设置",
    subtitle: "管理环境变量、备份、HTTPS、系统更新与通行密钥。",
  },
};

export function AdminPage() {
  const navigate = useNavigate();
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

  // Header actions open dialogs owned by the active page.
  const [storageSignal, setStorageSignal] = useState(0);
  const [securityEditorSignal, setSecurityEditorSignal] = useState(0);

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
  } else if (tab === "storage") {
    actions = (
      <Button
        size="sm"
        data-testid="storage-backend-new"
        onClick={() => setStorageSignal((value) => value + 1)}
      >
        ＋ 添加存储后端
      </Button>
    );
  } else if (tab === "security" && canAdmin) {
    actions = (
      <Button
        size="sm"
        data-testid="admin-policy-edit"
        onClick={() => setSecurityEditorSignal((value) => value + 1)}
      >
        编辑策略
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
            createSignal={storageSignal}
          />
        ) : null}
        {tab === "plugins" ? (
          <AdminPluginsTab
            onNotice={setNotice}
            onError={setError}
            onOpenExtensions={() => navigate("/extensions")}
          />
        ) : null}
        {tab === "security" ? (
          canAdmin ? (
            <AdminSecurityTab
              onNotice={setNotice}
              onError={setError}
              editorSignal={securityEditorSignal}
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
