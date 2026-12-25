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
import { useT } from "@/lib/i18n";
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

const META_KEYS: Record<Tab, { title: string; subtitle: string }> = {
  users: { title: "page.admin.users.title", subtitle: "page.admin.users.subtitle" },
  models: { title: "page.admin.models.title", subtitle: "page.admin.models.subtitle" },
  storage: { title: "page.admin.storage.title", subtitle: "page.admin.storage.subtitle" },
  plugins: { title: "page.admin.plugins.title", subtitle: "page.admin.plugins.subtitle" },
  security: { title: "page.admin.security.title", subtitle: "page.admin.security.subtitle" },
  app: { title: "page.admin.app.title", subtitle: "page.admin.app.subtitle" },
};

export function AdminPage() {
  const tr = useT();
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
    ? {
        title: tr("page.admin.security.title"),
        subtitle: "Audit logs are read-only; policy configuration requires admin permission.",
      }
    : {
        title: tr(META_KEYS[tab].title as "page.admin.users.title"),
        subtitle: tr(META_KEYS[tab].subtitle as "page.admin.users.subtitle"),
      };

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
