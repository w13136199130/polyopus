import { useEffect, useRef, useState, type CSSProperties } from "react";
import { StatusTag, Switch } from "@/components/ui";
import { useCan } from "@/lib/auth/permissions";
import type { AgentRow } from "@/lib/api/wire";
import icons from "@/layouts/icons";
import { expertText, useExpertT } from "@/lib/expertI18n";
import type { AgentManagePanel } from "./manage/AgentManageDrawers";
import styles from "./AgentCard.module.css";

const ACCENTS = ["#e11d48", "#7c3aed", "#2563eb", "#0891b2", "#059669", "#d97706"];

function accentFor(agentId: string): string {
  let hash = 0;
  for (const char of agentId) hash = (hash * 31 + char.charCodeAt(0)) >>> 0;
  return ACCENTS[hash % ACCENTS.length];
}

function statusLabel(agent: AgentRow): string {
  if (agent.status === "published") {
    return expertText("已发布 v{version}", { version: agent.version });
  }
  if (agent.status === "disabled") return expertText("已停用");
  return expertText("草稿");
}

const MENU: Array<[AgentManagePanel, string]> = [
  ["skills", "技能"],
  ["subagents", "子智能体"],
  ["tools", "工具"],
  ["plugins", "插件"],
  ["mbti", "MBTI"],
  ["memory", "记忆"],
  ["channels", "通道"],
];

function IconAction({
  label, path, testId, disabled, onClick,
}: {
  label: string;
  path: string;
  testId: string;
  disabled?: boolean;
  onClick: () => void;
}) {
  return (
    <button
      type="button"
      className={styles.iconButton}
      title={label}
      aria-label={label}
      data-testid={testId}
      disabled={disabled}
      onClick={onClick}
    >
      <svg viewBox="0 0 24 24" aria-hidden="true">
        <path d={path} />
      </svg>
    </button>
  );
}

export interface AgentCardProps {
  agent: AgentRow;
  canWrite: boolean;
  /** Owner-only writes; shared experts stay read-only. */
  canManage?: boolean;
  shared?: boolean;
  onOpen: () => void;
  onTest: () => void;
  onPublish: () => void;
  onDelete: () => void;
  onUninstall?: () => void;
  onWorkspace?: () => void;
  onRefresh?: () => void;
  onToggle?: (next: boolean) => void;
  onManage?: (panel: AgentManagePanel) => void;
}

export function AgentCard({
  agent,
  canWrite,
  canManage = canWrite,
  shared = false,
  onOpen,
  onTest,
  onPublish,
  onDelete,
  onUninstall,
  onWorkspace,
  onRefresh,
  onToggle,
  onManage,
}: AgentCardProps) {
  const ct = useExpertT();
  const [menuOpen, setMenuOpen] = useState(false);
  const menuRef = useRef<HTMLDivElement | null>(null);
  const canChannels = useCan("channel:read");
  const published = agent.status === "published";
  const accent = agent.color || accentFor(agent.agentId);
  const menuItems = MENU.filter(([panel]) => panel !== "channels" || canChannels);

  useEffect(() => {
    if (!menuOpen) return;
    function onPointerDown(event: MouseEvent) {
      if (!menuRef.current?.contains(event.target as Node)) setMenuOpen(false);
    }
    function onKeyDown(event: KeyboardEvent) {
      if (event.key === "Escape") setMenuOpen(false);
    }
    window.addEventListener("mousedown", onPointerDown);
    window.addEventListener("keydown", onKeyDown);
    return () => {
      window.removeEventListener("mousedown", onPointerDown);
      window.removeEventListener("keydown", onKeyDown);
    };
  }, [menuOpen]);

  return (
    <article
      className={`${styles.card} ${menuOpen ? styles.menuOpen : ""}`}
      data-testid="agent-row"
      style={{ "--agent-accent": accent } as CSSProperties}
    >
      <span className={styles.accent} aria-hidden="true" />
      <div className={styles.head}>
        <span className={styles.avatar}>
          {agent.avatar?.startsWith("data:image/") ? (
            <img src={agent.avatar} alt={agent.name} />
          ) : (
            agent.avatar || agent.name.slice(0, 1).toUpperCase()
          )}
        </span>
        <div className={styles.identity}>
          <b className={styles.name} title={agent.name}>{agent.name}</b>
          <span className={styles.id} title={agent.agentId}>{ct("专家 ID · {id}", { id: agent.agentId })}</span>
          <div className={styles.meta}>
            <StatusTag
              tone={agent.status === "published" ? "green" : "amber"}
              testId="agent-status"
            >
              {statusLabel(agent)}
            </StatusTag>
            {agent.tagline ? (
              <span className={styles.model}>{agent.tagline}</span>
            ) : null}
            <span className={styles.model}>{agent.model || ct("默认模型")}</span>
            {agent.market?.source === "expert-market" ? (
              <span className={styles.model}>{ct("专家市场")}</span>
            ) : null}
            {shared ? (
              <span className={styles.model}>{ct("共享 · 只读")}</span>
            ) : null}
          </div>
        </div>
        <Switch
          checked={published}
          label={published
            ? ct("停用 {name}", { name: agent.name })
            : ct("启用 {name}", { name: agent.name })}
          testId={`agent-toggle-${agent.agentId}`}
          disabled={!canManage || !onToggle}
          onChange={(next) => onToggle?.(next)}
        />
      </div>
      <p className={styles.desc}>{agent.description || ct("无描述")}</p>
      <div className={styles.actions}>
        <IconAction
          label={ct("工作区")}
          path={icons.folder}
          testId="agent-workspace"
          onClick={() => onWorkspace?.()}
        />
        <IconAction
          label={ct("刷新")}
          path={icons.refresh}
          testId="agent-refresh"
          onClick={() => onRefresh?.()}
        />
        <IconAction
          label={ct("编辑专家")}
          path={icons.edit}
          testId="agent-open"
          disabled={!canManage}
          onClick={onOpen}
        />
        <IconAction
          label={ct("删除专家")}
          path={icons.trash}
          testId="agent-delete"
          disabled={!canManage}
          onClick={onDelete}
        />
        <IconAction
          label={published ? ct("更新发布") : ct("发布")}
          path={icons.upload}
          testId="agent-publish"
          disabled={!canManage}
          onClick={onPublish}
        />
        <div className={styles.menuWrap} ref={menuRef}>
          <button
            type="button"
            className={styles.iconButton}
            title={canManage ? ct("更多") : ct("共享专家只读")}
            aria-label={ct("更多")}
            aria-expanded={menuOpen}
            data-testid="agent-more"
            disabled={!canManage}
            onClick={() => setMenuOpen((open) => !open)}
          >
            <svg viewBox="0 0 24 24" aria-hidden="true">
              <path d={icons.more} />
            </svg>
          </button>
          {menuOpen ? (
            <div className={styles.menu}>
              {menuItems.map(([panel, label]) => (
                <button
                  key={panel}
                  type="button"
                  data-testid={`agent-manage-${panel}`}
                  onClick={() => {
                    setMenuOpen(false);
                    onManage?.(panel);
                  }}
                >
                  {ct(label)}
                </button>
              ))}
              {onUninstall ? (
                <>
                  <span className={styles.menuSep} />
                  <button
                    type="button"
                    className={styles.menuDanger}
                    data-testid="agent-uninstall"
                    onClick={() => {
                      setMenuOpen(false);
                      onUninstall();
                    }}
                  >
                    {ct("卸载专家包")}
                  </button>
                </>
              ) : null}
            </div>
          ) : null}
        </div>
        <span className={styles.spacer} />
        <button
          type="button"
          className={styles.chatButton}
          data-testid="agent-try"
          onClick={onTest}
        >
          {ct("对话")}
          <svg viewBox="0 0 24 24" aria-hidden="true">
            <path d={icons.chev} />
          </svg>
        </button>
      </div>
    </article>
  );
}
