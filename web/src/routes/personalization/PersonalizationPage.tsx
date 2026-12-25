/** 个性化：页头右上角模块切换 + 对应面板（对齐 Octop 交互）。 */

import { useEffect, useRef, useState } from "react";
import { Link, useSearchParams } from "react-router";
import { Button } from "@/components/ui";
import { useAgents } from "@/features/agents/api";
import { CapabilitySummary } from "@/features/capabilities/CapabilitySummary";
import { PageShell } from "@/layouts/PageShell";
import { useT } from "@/lib/i18n";
import { usePersonalizationShellT } from "@/lib/personalizationShellI18n";
import { useCan } from "@/lib/auth/permissions";
import { useSession } from "@/lib/auth/session";
import icons, { type IconName } from "@/layouts/icons";
import { AgentConfigDrawer } from "./AgentConfigDrawer";
import { MemoryPanel } from "./MemoryPanel";
import { ProfileFilesPanel } from "./ProfileFilesPanel";
import {
  ChannelsPanel,
  KnowledgePanel,
  PluginsPanel,
  ToolsPanel,
} from "./PersonalizationPanels";
import { SkillsPanel } from "./SkillsPanel";
import { SubagentsPanel } from "./SubagentsPanel";
import { MbtiPanel } from "./MbtiPanel";
import styles from "./PersonalizationPage.module.css";

type Tab =
  | "skills" | "subagents" | "tools" | "plugins" | "mbti"
  | "memory" | "knowledge" | "channels" | "files";

const MODULES: Array<[Tab, string, IconName]> = [
  ["skills", "技能", "spark"],
  ["subagents", "子智能体", "users"],
  ["tools", "工具", "sliders"],
  ["plugins", "插件", "puzzle"],
  ["knowledge", "知识库", "database"],
  ["mbti", "MBTI", "bot"],
  ["memory", "记忆", "book"],
  ["channels", "通道", "cloud"],
];

export function PersonalizationPage() {
  const tr = useT();
  const ct = usePersonalizationShellT();
  const [params, setParams] = useSearchParams();
  const [configOpen, setConfigOpen] = useState(false);
  const expertRailRef = useRef<HTMLDivElement | null>(null);
  const [railOverflow, setRailOverflow] = useState({ left: false, right: false });
  const canChannels = useCan("channel:read");
  const { user } = useSession();
  const modules = MODULES.filter(([key]) => key !== "channels" || canChannels);
  const agentsQuery = useAgents();
  const agents = (agentsQuery.data?.items ?? []).filter(
    (agent) => agent.createdBy === user?.userId,
  );
  const expertParam = params.get("agent");
  const selectedAgent = agents.find((agent) => agent.agentId === expertParam)
    ?? agents[0]
    ?? null;
  const tabParam = params.get("tab");
  const valid = modules.some(([key]) => key === tabParam) || tabParam === "files";
  const tab: Tab = valid ? (tabParam as Tab) : "skills";
  const agentIds = agents.map((agent) => agent.agentId).join("|");

  function syncRailEdges() {
    const rail = expertRailRef.current;
    if (!rail) {
      setRailOverflow({ left: false, right: false });
      return;
    }
    const left = rail.scrollLeft > 1;
    const right = rail.scrollLeft + rail.clientWidth < rail.scrollWidth - 1;
    setRailOverflow((current) => (
      current.left === left && current.right === right
        ? current
        : { left, right }
    ));
  }

  function scrollRail(direction: -1 | 1) {
    const rail = expertRailRef.current;
    if (!rail) return;
    const amount = Math.max(220, Math.round(rail.clientWidth * 0.7));
    if (typeof rail.scrollBy === "function") {
      rail.scrollBy({ left: direction * amount, behavior: "smooth" });
    } else {
      rail.scrollLeft += direction * amount;
      syncRailEdges();
    }
  }

  useEffect(() => {
    syncRailEdges();
    const rail = expertRailRef.current;
    if (!rail || typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(syncRailEdges);
    observer.observe(rail);
    return () => observer.disconnect();
  }, [agentIds]);

  useEffect(() => {
    const rail = expertRailRef.current;
    const active = rail?.querySelector<HTMLElement>("[data-active='true']");
    if (active && typeof active.scrollIntoView === "function") {
      active.scrollIntoView({ block: "nearest", inline: "nearest" });
    }
    syncRailEdges();
  }, [selectedAgent?.agentId, tab, agentIds]);

  function go(next: Tab) {
    const query = new URLSearchParams(params);
    if (next === "skills") query.delete("tab");
    else query.set("tab", next);
    setParams(query, { replace: true });
  }

  function selectExpert(agentId: string) {
    const query = new URLSearchParams(params);
    query.set("agent", agentId);
    setParams(query, { replace: true });
  }

  return (
    <PageShell
      title={tr("page.personalization.title", {
        section: tr(`page.personalization.${tab}` as "page.personalization.skills"),
      })}
      subtitle={tr("page.personalization.subtitle")}
      actions={(
        <nav className={styles.moduleSwitch} aria-label={ct("个性化功能")}>
          {modules.map(([key, label, icon]) => (
            <button
              key={key}
              type="button"
              className={`${styles.moduleBtn} ${
                tab === key ? styles.moduleOn : ""
              }`}
              aria-pressed={tab === key}
              data-testid={`personalization-tab-${key}`}
              onClick={() => go(key)}
            >
              <svg viewBox="0 0 24 24" aria-hidden="true">
                <path d={icons[icon]} />
              </svg>
              <span className={styles.moduleLabel}>{ct(label)}</span>
            </button>
          ))}
        </nav>
      )}
    >
      <div className={styles.page}>
        {tab !== "files" ? (
          <div
            className={`${styles.skillsExpertBar} ${styles.personalizationExpertBar}`}
            data-testid="personalization-expert-bar"
          >
            <span className={styles.skillsExpertLabel}>{ct("专家")}</span>
            {agentsQuery.isLoading ? (
              <span className={styles.miniMeta}>{ct("载入专家…")}</span>
            ) : agents.length === 0 ? (
              <span className={styles.miniMeta}>{ct("暂无专家，先创建并发布一个专家")}</span>
            ) : (
              <div className={styles.expertRail}>
                {railOverflow.left ? (
                  <button
                    type="button"
                    className={styles.expertRailArrow}
                    aria-label={ct("向左滚动专家")}
                    data-testid="expert-scroll-left"
                    onClick={() => scrollRail(-1)}
                  >
                    <svg viewBox="0 0 24 24" aria-hidden="true">
                      <path d="m15 6-6 6 6 6" />
                    </svg>
                  </button>
                ) : null}
                <div
                  ref={expertRailRef}
                  className={styles.expertRailScroller}
                  data-testid="personalization-expert-rail"
                  onScroll={syncRailEdges}
                >
                  {agents.map((agent) => (
                    <button
                      key={agent.agentId}
                      type="button"
                      className={`${styles.skillsExpertChip} ${
                        agent.agentId === selectedAgent?.agentId
                          ? styles.skillsExpertChipOn
                          : ""
                      }`}
                      data-testid={`personalization-expert-${agent.agentId}`}
                      data-active={agent.agentId === selectedAgent?.agentId}
                      title={agent.name}
                      onClick={() => selectExpert(agent.agentId)}
                    >
                      {agent.name}
                      {agent.status !== "published" ? ct(" · 草稿") : ""}
                    </button>
                  ))}
                </div>
                {railOverflow.right ? (
                  <button
                    type="button"
                    className={styles.expertRailArrow}
                    aria-label={ct("向右滚动专家")}
                    data-testid="expert-scroll-right"
                    onClick={() => scrollRail(1)}
                  >
                    <svg viewBox="0 0 24 24" aria-hidden="true">
                      <path d="m9 6 6 6-6 6" />
                    </svg>
                  </button>
                ) : null}
              </div>
            )}
            <Link
              to="/agents?new=1"
              className={`${styles.skillsExpertChip} ${styles.expertAddChip}`}
              title={ct("新建专家")}
              aria-label={ct("新建专家")}
            >
              ＋
            </Link>
            <span className={styles.spacer} />
            <Button
              size="sm"
              variant="outline"
              data-testid="personalization-config"
              disabled={!selectedAgent}
              onClick={() => setConfigOpen(true)}
            >
              {ct("配置操作")}
            </Button>
          </div>
        ) : null}
        {tab !== "files" && selectedAgent ? (
          <CapabilitySummary agent={selectedAgent} />
        ) : null}
        {tab === "skills" ? (
          <div className={styles.panel}>
            <SkillsPanel
              expertId={selectedAgent?.agentId}
              hideExpertBar
              catalogBindings={false}
            />
          </div>
        ) : null}
        {tab === "subagents" ? <SubagentsPanel agent={selectedAgent} /> : null}
        {tab === "tools" ? <ToolsPanel agent={selectedAgent} /> : null}
        {tab === "plugins" ? <PluginsPanel agent={selectedAgent} /> : null}
        {tab === "knowledge" ? <KnowledgePanel agent={selectedAgent} /> : null}
        {tab === "mbti" ? (
          <div className={styles.panel}>
            <MbtiPanel agent={selectedAgent ?? undefined} />
          </div>
        ) : null}
        {tab === "memory" ? (
          <MemoryPanel agentId={selectedAgent?.agentId} />
        ) : null}
        {tab === "files" ? (
          <>
            <div className={styles.filesLink}>
              <span>{ct("只读文件视图；修改请到账号设置或记忆页。")}</span>
              <Button
                size="sm"
                variant="outline"
                data-testid="personalization-files-back"
                onClick={() => go("memory")}
              >
                {ct("返回记忆")}
              </Button>
            </div>
            <ProfileFilesPanel />
          </>
        ) : null}
        {tab === "channels" && canChannels ? (
          <ChannelsPanel agent={selectedAgent} />
        ) : null}
        <AgentConfigDrawer
          open={configOpen}
          agent={selectedAgent}
          agents={agents}
          onClose={() => setConfigOpen(false)}
        />
      </div>
    </PageShell>
  );
}
