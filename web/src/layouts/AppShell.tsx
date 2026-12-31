import { Navigate, Outlet, useLocation } from "react-router";
import { useSession } from "@/lib/auth/session";
import { Sidebar } from "./Sidebar";
import { MobileNav } from "./MobileNav";
import { CommandPalette } from "./CommandPalette";
import { t, useLocale } from "@/lib/i18n";
import styles from "./AppShell.module.css";

/**
 * Layout + auth guard (docs/49 §6): unauthenticated visits bounce to
 * /login carrying the current path, so login can return to it.
 */
export function AppShell() {
  useLocale();
  const { status } = useSession();
  const location = useLocation();

  if (status === "loading") {
    return <div className={styles.center}>{t("shell.loading")}</div>;
  }
  if (status === "anon") {
    return <Navigate to="/login" replace state={{ from: location.pathname }} />;
  }
  const chatRoute = location.pathname === "/chat"
    || location.pathname.startsWith("/chat/");
  return (
    <div className={styles.shell}>
      {chatRoute ? null : <Sidebar />}
      <main className={styles.main}>
        <Outlet />
      </main>
      <MobileNav />
      <CommandPalette />
    </div>
  );
}
