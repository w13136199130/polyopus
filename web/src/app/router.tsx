import { lazy, Suspense, type ComponentType, type ReactNode } from "react";
import { Navigate, createBrowserRouter, type RouteObject } from "react-router";
import { PageLoading } from "@/components/ui";
import { AppShell } from "@/layouts/AppShell";
import { LoginPage } from "@/routes/auth/LoginPage";
import { ComingSoonPage } from "@/routes/ComingSoonPage";
import { CAPABILITIES } from "@/lib/capabilities.gen";
import { useSharedUiT } from "@/lib/sharedUiI18n";
import { NotFoundPage } from "@/routes/NotFoundPage";
import { ChatPage } from "@/routes/chat/ChatPage";
import { RouteError } from "./route-error";
import { RequirePermission } from "@/routes/RequirePermission";

/**
 * Route-level code splitting: chat stays eager (it is the default entry), the
 * rest loads on first navigation. Named exports are adapted to `default` so
 * React.lazy can consume them.
 */
function routePage(
  loader: () => Promise<{ default: ComponentType }>,
) {
  return lazy(loader);
}

const AgentsPage = routePage(() =>
  import("@/routes/agents/AgentsPage").then((m) => ({ default: m.AgentsPage })));
const AutomationPage = routePage(() =>
  import("@/routes/automation/AutomationPage")
    .then((m) => ({ default: m.AutomationPage })));
const SkillsPage = routePage(() =>
  import("@/routes/skills/SkillsPage").then((m) => ({ default: m.SkillsPage })));
const AdminPage = routePage(() =>
  import("@/routes/admin/AdminPage").then((m) => ({ default: m.AdminPage })));
const ConnectionsPage = routePage(() =>
  import("@/routes/connections/ConnectionsPage")
    .then((m) => ({ default: m.ConnectionsPage })));
const ChannelsPage = routePage(() =>
  import("@/routes/connections/ChannelsPage")
    .then((m) => ({ default: m.ChannelsPage })));
const SourcesPage = routePage(() =>
  import("@/routes/connections/SourcesPage")
    .then((m) => ({ default: m.SourcesPage })));
const ExtensionsPage = routePage(() =>
  import("@/routes/extensions/ExtensionsPage")
    .then((m) => ({ default: m.ExtensionsPage })));
const KnowledgePage = routePage(() =>
  import("@/routes/knowledge/KnowledgePage")
    .then((m) => ({ default: m.KnowledgePage })));
const NotificationsPage = routePage(() =>
  import("@/routes/notifications/NotificationsPage")
    .then((m) => ({ default: m.NotificationsPage })));
const PersonalizationPage = routePage(() =>
  import("@/routes/personalization/PersonalizationPage")
    .then((m) => ({ default: m.PersonalizationPage })));
const SettingsPage = routePage(() =>
  import("@/routes/settings/SettingsPage")
    .then((m) => ({ default: m.SettingsPage })));
const KIT_ENABLED =
  import.meta.env.DEV || import.meta.env.VITE_ENABLE_KIT === "1";
const KitPage = routePage(() =>
  import("@/routes/kit/KitPage").then((m) => ({ default: m.KitPage })));
const TasksPage = routePage(() =>
  import("@/routes/tasks/TasksPage").then((m) => ({ default: m.TasksPage })));
const InboxPage = routePage(() =>
  import("@/routes/tasks/InboxPage").then((m) => ({ default: m.InboxPage })));
const UsagePage = routePage(() =>
  import("@/routes/usage/UsagePage").then((m) => ({ default: m.UsagePage })));
const WorkspacePage = routePage(() =>
  import("@/routes/workspace/WorkspacePage")
    .then((m) => ({ default: m.WorkspacePage })));

function RouteLoading() {
  const t = useSharedUiT();
  return <PageLoading label={t("载入页面…")} />;
}

function load(node: ReactNode): ReactNode {
  return (
    <Suspense fallback={<RouteLoading />}>
      {node}
    </Suspense>
  );
}

/** ComingSoon pages are generated from contracts/capabilities.json. */
const plannedPageRoutes: RouteObject[] = CAPABILITIES.flatMap((capability) => {
  if (
    capability.kind !== "page" ||
    capability.status !== "planned" ||
    !capability.route
  ) {
    return [];
  }
  return [
    {
      path: capability.route.replace(/^\//, ""),
      element: (
        <ComingSoonPage
          title={capability.title}
          milestone={capability.milestone}
          note={capability.note}
        />
      ),
    },
  ];
});

/**
 * Four-group / 21-entry navigation (docs/04 §2.2, docs/52 §2). Pages whose
 * backend domain has not shipped yet are explicit ComingSoon placeholders, so
 * the rail never lies about what exists (docs/48 §0.5 F2).
 *
 * `/settings`, `/teams`, `/notifications` and `/extensions` stay as
 * compatibility routes but are absent from the nav model. `/__kit` renders the
 * UI kit gallery for dev/visual checks; production builds render 404 and the
 * server also blocks the path outside dev/test (O-26).
 */
export const appRoutes: RouteObject[] = [
  { path: "/login", element: <LoginPage /> },
  {
    path: "/__kit",
    element: KIT_ENABLED ? load(<KitPage />) : <NotFoundPage />,
  },
  {
    path: "/",
    element: <AppShell />,
    errorElement: <RouteError />,
    children: [
      { index: true, element: <Navigate to="/chat" replace /> },
      { path: "chat", element: <RequirePermission permission="chat:read"><ChatPage /></RequirePermission> },
      { path: "chat/:threadId", element: <RequirePermission permission="chat:read"><ChatPage /></RequirePermission> },
      { path: "tasks", element: <RequirePermission permission="ticket:read">{load(<TasksPage />)}</RequirePermission> },
      { path: "tasks/:ticketId", element: <RequirePermission permission="ticket:read">{load(<TasksPage />)}</RequirePermission> },
      { path: "inbox", element: <RequirePermission permission="attention:read">{load(<InboxPage />)}</RequirePermission> },
      { path: "automation", element: <RequirePermission permission="cron:read">{load(<AutomationPage />)}</RequirePermission> },
      { path: "usage", element: <RequirePermission permission="usage:read">{load(<UsagePage />)}</RequirePermission> },
      { path: "workspace", element: <RequirePermission permission="chat:read">{load(<WorkspacePage />)}</RequirePermission> },
      { path: "agents", element: <RequirePermission permission="agent:read">{load(<AgentsPage />)}</RequirePermission> },
      { path: "teams", element: <RequirePermission permission="team:read"><Navigate to="/agents?tab=team" replace /></RequirePermission> },
      { path: "knowledge", element: <RequirePermission permission="knowledge:read">{load(<KnowledgePage />)}</RequirePermission> },
      { path: "connections", element: <RequirePermission permission="connector:read">{load(<ConnectionsPage />)}</RequirePermission> },
      { path: "channels", element: <RequirePermission permission="channel:read">{load(<ChannelsPage />)}</RequirePermission> },
      { path: "sources", element: <RequirePermission permission="source:read">{load(<SourcesPage />)}</RequirePermission> },
      { path: "skills", element: <RequirePermission permission="agent:read">{load(<SkillsPage />)}</RequirePermission> },
      { path: "personalization", element: <RequirePermission permission="settings:read">{load(<PersonalizationPage />)}</RequirePermission> },
      ...plannedPageRoutes,
      { path: "extensions", element: <RequirePermission permission="admin:write">{load(<ExtensionsPage />)}</RequirePermission> },
      { path: "settings", element: <RequirePermission permission="settings:read">{load(<SettingsPage />)}</RequirePermission> },
      { path: "notifications", element: load(<NotificationsPage />) },
      { path: "admin", element: <RequirePermission anyOf={["user:read", "admin:write", "audit:read"]}>{load(<AdminPage />)}</RequirePermission> },
      { path: "*", element: <NotFoundPage /> },
    ],
  },
];

export const router = createBrowserRouter(appRoutes);

/** Flatten routes into their full paths (index children count as the parent). */
export function flattenPaths(routes: RouteObject[], prefix = ""): string[] {
  const out: string[] = [];
  for (const route of routes) {
    const path = route.path;
    if (typeof path !== "string") continue;
    const full = path.startsWith("/")
      ? path
      : prefix === ""
        ? path
        : prefix === "/"
          ? `/${path}`
          : `${prefix}/${path}`;
    out.push(full);
    if (route.children) out.push(...flattenPaths(route.children, full));
  }
  return out;
}
