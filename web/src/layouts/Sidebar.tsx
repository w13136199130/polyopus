import { useEffect, useState } from "react";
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
import { t, useLocale } from "@/lib/i18n";
import icons, { type IconName } from "./icons";
import { AccountMenu } from "./AccountMenu";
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
  useLocale();
  const { user } = useSession();
  const [collapsed, setCollapsed] = useState(readCollapsed);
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

      <AccountMenu />
    </nav>
  );
}
