/** 个性化：页头右上角模块切换 + 对应面板（对齐 Octop 交互）。 */

import { useSearchParams } from "react-router";
import { Button } from "@/components/ui";
import { PageShell } from "@/layouts/PageShell";
import icons, { type IconName } from "@/layouts/icons";
import { MemoryPanel } from "./MemoryPanel";
import { ProfileFilesPanel } from "./ProfileFilesPanel";
import {
  ChannelsPanel,
  PluginsPanel,
  SubagentsPanel,
  ToolsPanel,
} from "./PersonalizationPanels";
import { SkillsPanel } from "./SkillsPanel";
import { MbtiPanel } from "./MbtiPanel";
import styles from "./PersonalizationPage.module.css";

type Tab =
  | "skills" | "subagents" | "tools" | "plugins" | "mbti"
  | "memory" | "channels" | "files";

const MODULES: Array<[Tab, string, IconName]> = [
  ["skills", "技能", "spark"],
  ["subagents", "子智能体", "users"],
  ["tools", "工具", "sliders"],
  ["plugins", "插件", "puzzle"],
  ["mbti", "MBTI", "bot"],
  ["memory", "记忆", "book"],
  ["channels", "通道", "cloud"],
];

const TITLES: Record<Tab, string> = {
  skills: "技能",
  subagents: "子智能体",
  tools: "工具",
  plugins: "插件",
  mbti: "MBTI",
  memory: "记忆",
  channels: "通道",
  files: "文件视图",
};

export function PersonalizationPage() {
  const [params, setParams] = useSearchParams();
  const tabParam = params.get("tab");
  const valid = MODULES.some(([key]) => key === tabParam) || tabParam === "files";
  const tab: Tab = valid ? (tabParam as Tab) : "skills";

  function go(next: Tab) {
    const query = new URLSearchParams(params);
    if (next === "skills") query.delete("tab");
    else query.set("tab", next);
    setParams(query, { replace: true });
  }

  return (
    <PageShell
      title={`个性化 / ${TITLES[tab]}`}
      subtitle="配置当前专家的技能、工具、插件、子智能体、通道、人格与记忆。"
      actions={(
        <nav className={styles.moduleSwitch} aria-label="个性化功能">
          {MODULES.map(([key, label, icon]) => (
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
              <span className={styles.moduleLabel}>{label}</span>
            </button>
          ))}
        </nav>
      )}
    >
      <div className={styles.page}>
        {tab === "skills" ? <div className={styles.panel}><SkillsPanel /></div> : null}
        {tab === "subagents" ? <SubagentsPanel /> : null}
        {tab === "tools" ? <ToolsPanel /> : null}
        {tab === "plugins" ? <PluginsPanel /> : null}
        {tab === "mbti" ? <div className={styles.panel}><MbtiPanel /></div> : null}
        {tab === "memory" ? (
          <>
            <div className={styles.filesLink}>
              <span>USER.md / MEMORY.md 是账号资料与记忆服务的只读视图。</span>
              <Button
                size="sm"
                variant="outline"
                data-testid="personalization-files-link"
                onClick={() => go("files")}
              >
                查看文件视图
              </Button>
            </div>
            <MemoryPanel />
          </>
        ) : null}
        {tab === "files" ? (
          <>
            <div className={styles.filesLink}>
              <span>只读文件视图；修改请到账号设置或记忆页。</span>
              <Button
                size="sm"
                variant="outline"
                data-testid="personalization-files-back"
                onClick={() => go("memory")}
              >
                返回记忆
              </Button>
            </div>
            <ProfileFilesPanel />
          </>
        ) : null}
        {tab === "channels" ? <ChannelsPanel /> : null}
      </div>
    </PageShell>
  );
}
