import { useEffect, useState, type ComponentProps } from "react";
import { Link, useLocation } from "react-router";
import { useSession } from "@/lib/auth/session";
import { hasPermission } from "@/lib/auth/permissions";
import { pendingInbox, useAttentions } from "@/lib/api/hooks";
import { t, useLocale } from "@/lib/i18n";
import { useChatT } from "@/lib/chatI18n";
import {
  NAV_GROUPS,
  NAV_ITEMS,
  isNavActive,
  navHref,
} from "@/app/nav";
import icons, { type IconName } from "@/layouts/icons";
import { AccountMenu } from "@/layouts/AccountMenu";
import { ThreadRail } from "./ThreadRail";
import styles from "./ChatSidebar.module.css";

type RailProps = ComponentProps<typeof ThreadRail>;

/**
 * DSH-style single chat sidebar: global entry links + new chat on top,
 * workspace/session list in the middle, account menu at the bottom.
 */
export function ChatSidebar({
  width, ...rail
}: Omit<RailProps, "inline" | "embedded" | "className"> & {
  width?: number;
}) {
  useLocale();
  const ct = useChatT();
  const location = useLocation();
  const { user } = useSession();
  const [moreOpen, setMoreOpen] = useState(false);
  const attentions = useAttentions();
  const pending = pendingInbox(attentions.data?.items).length;
  const visible = NAV_ITEMS.filter(
    (item) => !item.permission || hasPermission(user, item.permission),
  );
  const mainItems = visible.filter((item) => item.group === "main");
  const moreGroups = NAV_GROUPS.filter((group) => group.key !== "main");
  const selectedAgent = rail.agents.find((agent) => (
    agent.agentId === rail.selectedAgentId && agent.status === "published"
  ));

  useEffect(() => {
    setMoreOpen(false);
  }, [location.pathname, location.search]);

  return (
    <aside
      className={styles.rail}
      aria-label={ct("会话列表")}
      style={width ? { width, flexBasis: width } : undefined}
    >
      <div className={styles.brand}>
        <span className={styles.logo}>P</span>
        <span className={styles.brandText}>
          <b>PolyOpus</b>
          <span>{t("shell.brandSub")}</span>
        </span>
      </div>

      <button
        type="button"
        className={styles.newChat}
        data-testid="new-chat"
        onClick={() => rail.onCreate(rail.selectedAgentId || null)}
        title={selectedAgent
          ? ct("用「{name}」新建", { name: selectedAgent.name })
          : ct("新会话")}
      >
        <svg viewBox="0 0 24 24" aria-hidden="true">
          <path d={icons.plus} />
        </svg>
        {ct("新会话")}
      </button>

      <nav className={styles.nav} aria-label={t("nav.main")}>
        {mainItems.map((item) => {
          const active = isNavActive(item, location.pathname, location.search);
          return (
            <Link
              key={`${item.path}${item.search ?? ""}`}
              to={navHref(item)}
              className={`${styles.navLink} ${active ? styles.navActive : ""}`}
              aria-current={active ? "page" : undefined}
            >
              <svg className={styles.navIcon} viewBox="0 0 24 24" aria-hidden="true">
                <path d={icons[item.icon as IconName]} />
              </svg>
              <span className={styles.navLabel}>{t(item.i18nKey)}</span>
              {item.soon ? <span className={styles.soon}>{t("nav.planned")}</span> : null}
              {item.badge === "inbox" && pending > 0 ? (
                <span className={styles.navBadge}>{pending > 99 ? "99+" : pending}</span>
              ) : null}
            </Link>
          );
        })}
        <button
          type="button"
          className={styles.navLink}
          aria-expanded={moreOpen}
          aria-label={t("nav.moreLabel")}
          data-testid="chat-nav-more"
          onClick={() => setMoreOpen((open) => !open)}
        >
          <svg className={styles.navIcon} viewBox="0 0 24 24" aria-hidden="true">
            <path d={icons.more} />
          </svg>
          <span className={styles.navLabel}>{t("nav.more")}</span>
          <span className={styles.moreChev} aria-hidden="true">{moreOpen ? "⌃" : "⌄"}</span>
        </button>
        {moreOpen ? (
          <div className={styles.morePanel} data-testid="chat-more-nav">
            {moreGroups.map((group) => {
              const items = visible.filter((item) => item.group === group.key);
              if (!items.length) return null;
              return (
                <div key={group.key}>
                  <div className={styles.moreLabel}>
                    {group.i18nKey ? t(group.i18nKey) : group.label}
                  </div>
                  {items.map((item) => {
                    const active = isNavActive(
                      item, location.pathname, location.search,
                    );
                    return (
                      <Link
                        key={`${item.path}${item.search ?? ""}`}
                        to={navHref(item)}
                        className={`${styles.moreLink} ${active ? styles.navActive : ""}`}
                        aria-current={active ? "page" : undefined}
                      >
                        {t(item.i18nKey)}
                      </Link>
                    );
                  })}
                </div>
              );
            })}
          </div>
        ) : null}
      </nav>

      <div className={styles.sessions}>
        <ThreadRail {...rail} inline />
      </div>
      <AccountMenu />
    </aside>
  );
}
