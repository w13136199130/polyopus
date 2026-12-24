import { useEffect, useRef, useState } from "react";
import { Link, useLocation } from "react-router";
import {
  NAV_GROUPS,
  NAV_ITEMS,
  isNavActive,
  navHref,
  type NavItem,
} from "@/app/nav";
import { useSession } from "@/lib/auth/session";
import { hasPermission } from "@/lib/auth/permissions";
import { pendingInbox, useAttentions } from "@/lib/api/hooks";
import { toggleTheme } from "@/lib/theme";
import { t, toggleLocale, useLocale } from "@/lib/i18n";
import icons, { type IconName } from "./icons";
import styles from "./Sidebar.module.css";

const COLLAPSE_KEY = "poly:rail-collapsed";

function readCollapsed(): boolean {
  try {
    return localStorage.getItem(COLLAPSE_KEY) === "1";
  } catch {
    return false;
  }
}

function NavButton({
  item,
  collapsed,
  badge,
}: {
  item: NavItem;
  collapsed: boolean;
  badge?: number;
}) {
  const location = useLocation();
  const active = isNavActive(item, location.pathname, location.search);
  const label = t(item.i18nKey);
  // Collapsed mode hides the label, so the title carries the accessible name.
  const title = collapsed
    ? `${label}${item.soon ? ` (${t("nav.planned")})` : ""}`
    : undefined;
  const chatRailToggle = item.path === "/chat" && active && !collapsed;
  return (
    <div className={styles.navRow}>
      <Link
        to={navHref(item)}
        title={title}
        className={`${styles.item} ${active ? styles.active : ""} ${
          chatRailToggle ? styles.itemWithToggle : ""
        }`}
        aria-current={active ? "page" : undefined}
      >
        <svg className={styles.icon} viewBox="0 0 24 24" aria-hidden="true">
          <path d={icons[item.icon as IconName]} />
        </svg>
        <span className={styles.label}>{label}</span>
        {item.soon ? <span className={styles.soon}>{t("nav.planned")}</span> : null}
        {badge ? (
          <span
            className={styles.badge}
            data-testid="nav-badge"
            aria-label={t("nav.pendingCount", undefined, { n: badge })}
          >
            {badge > 99 ? "99+" : badge}
          </span>
        ) : null}
      </Link>
      {chatRailToggle ? (
        <button
          type="button"
          className={styles.chatRailToggle}
          data-testid="nav-chat-rail-toggle"
          title={t("shell.railToggle")}
          aria-label={t("shell.railToggle")}
          onClick={() => window.dispatchEvent(
            new CustomEvent("poly:toggle-chat-rail"),
          )}
        >
          <svg viewBox="0 0 24 24" aria-hidden="true">
            <rect x="3" y="4" width="18" height="16" rx="2" />
            <path d="M9 4v16" />
          </svg>
        </button>
      ) : null}
    </div>
  );
}

export function Sidebar() {
  const locale = useLocale();
  const { user, logout } = useSession();
  const [collapsed, setCollapsed] = useState(readCollapsed);
  const [accountOpen, setAccountOpen] = useState(false);
  const accountRef = useRef<HTMLDivElement | null>(null);
  const attentionsQuery = useAttentions();
  const pendingCount = pendingInbox(attentionsQuery.data?.items).length;

  useEffect(() => {
    try {
      localStorage.setItem(COLLAPSE_KEY, collapsed ? "1" : "0");
    } catch {
      /* private mode: collapse still works for this tab */
    }
  }, [collapsed]);

  const visible = NAV_ITEMS.filter(
    (item) => !item.permission || hasPermission(user, item.permission),
  );
  const role = user?.roles?.includes("admin")
    ? t("role.admin")
    : user?.roles?.includes("auditor")
      ? t("role.auditor")
      : t("role.member");
  const canAdmin = hasPermission(user, "admin:write");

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
  const initial = (user?.displayName || user?.username || "?").slice(0, 1).toUpperCase();

  return (
    <nav
      className={`${styles.rail} ${collapsed ? styles.collapsed : ""}`}
      aria-label={t("nav.main")}
    >
      <div className={styles.brand}>
        <span className={styles.logo}>P</span>
        <span className={styles.brandText}>
          <b>PolyOpus</b>
          <span>{t("shell.brandSub")}</span>
        </span>
        <button
          type="button"
          className={styles.collapse}
          aria-label={collapsed ? t("shell.expand") : t("shell.collapse")}
          data-testid="rail-collapse"
          onClick={() => setCollapsed((value) => !value)}
        >
          <svg className={styles.collapseIcon} viewBox="0 0 24 24" aria-hidden="true">
            <path d={icons.chev} />
          </svg>
        </button>
      </div>

      <div className={styles.nav}>
        {NAV_GROUPS.map(({ key, label, i18nKey }) => {
          const items = visible.filter((entry) => entry.group === key);
          if (items.length === 0) return null;
          return (
            <div key={key} className={styles.group}>
              {label ? <div className={styles.groupLabel}>{i18nKey ? t(i18nKey) : label}</div> : null}
              {items.map((entry) => (
                <NavButton
                  key={`${entry.path}${entry.search ?? ""}`}
                  item={entry}
                  collapsed={collapsed}
                  badge={entry.badge === "inbox" ? pendingCount : undefined}
                />
              ))}
            </div>
          );
        })}
      </div>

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
    </nav>
  );
}
