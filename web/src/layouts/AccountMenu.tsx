import { useEffect, useRef, useState } from "react";
import { Link } from "react-router";
import { useSession } from "@/lib/auth/session";
import { hasPermission } from "@/lib/auth/permissions";
import { toggleTheme } from "@/lib/theme";
import { t, toggleLocale, useLocale } from "@/lib/i18n";
import styles from "./Sidebar.module.css";

/** Shared account footer used by the global sidebar and the chat sidebar. */
export function AccountMenu() {
  const locale = useLocale();
  const { user, logout } = useSession();
  const [accountOpen, setAccountOpen] = useState(false);
  const accountRef = useRef<HTMLDivElement | null>(null);
  const role = user?.roles?.includes("admin")
    ? t("role.admin")
    : user?.roles?.includes("auditor")
      ? t("role.auditor")
      : t("role.member");
  const canAdmin = hasPermission(user, "admin:write");
  const initial = (user?.displayName || user?.username || "?").slice(0, 1).toUpperCase();

  useEffect(() => {
    if (!accountOpen) return;
    function onPointer(event: PointerEvent) {
      if (!accountRef.current?.contains(event.target as Node)) setAccountOpen(false);
    }
    function onKey(event: KeyboardEvent) {
      if (event.key === "Escape") setAccountOpen(false);
    }
    document.addEventListener("pointerdown", onPointer);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("pointerdown", onPointer);
      document.removeEventListener("keydown", onKey);
    };
  }, [accountOpen]);

  return (
    <div className={styles.foot}>
      <div className={styles.user} ref={accountRef}>
        <button
          type="button"
          className={styles.userTrigger}
          aria-haspopup="menu"
          aria-expanded={accountOpen}
          data-testid="account-menu-trigger"
          onClick={() => setAccountOpen((open) => !open)}
        >
          <span className={styles.avatar}>{initial}</span>
          <span className={styles.userMeta}>
            <span className={styles.userName} title={user?.displayName}>
              {user?.displayName ?? user?.username ?? ""}
            </span>
            <span className={styles.userRole}>{role} · {t("account.personal")}</span>
          </span>
          <span className={`${styles.chev} ${accountOpen ? styles.chevOpen : ""}`} aria-hidden="true">⌃</span>
        </button>

        {accountOpen ? (
          <div className={styles.accountMenu} role="menu" data-testid="account-menu">
            <div className={styles.accountHead}>
              <b>{user?.displayName ?? user?.username}</b>
              <span>@{user?.username} · {role}</span>
            </div>
            <Link to="/settings" role="menuitem" onClick={() => setAccountOpen(false)}>
              {t("account.settings")}
            </Link>
            {canAdmin ? (
              <Link to="/admin" role="menuitem" onClick={() => setAccountOpen(false)}>
                {t("account.admin")}
              </Link>
            ) : null}
            <button type="button" role="menuitem" onClick={() => toggleTheme()}>
              {t("account.theme")}
            </button>
            <button
              type="button"
              role="menuitem"
              data-testid="account-locale-toggle"
              onClick={() => toggleLocale()}
            >
              {t("account.language")} · {locale === "zh-CN"
                ? t("account.languageTo")
                : t("account.languageToBack")}
            </button>
            <button
              type="button"
              role="menuitem"
              className={styles.accountDanger}
              onClick={() => {
                setAccountOpen(false);
                void logout();
              }}
            >
              {t("account.logout")}
            </button>
          </div>
        ) : null}
      </div>
    </div>
  );
}
