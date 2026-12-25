/**
 * Admin → 模型配置: six sub-tabs (prototype v7 §13).
 *
 * Only 对话模型 is wired to the backend today; the other model families have
 * no provider kind or runtime in the registry yet, so they are explicit v1.1
 * placeholders instead of fake configuration forms.
 */

import { useSearchParams } from "react-router";
import { Tabs } from "@/components/ui";
import icons, { type IconName } from "@/layouts/icons";
import { useAdminModelsT } from "@/lib/adminModelsI18n";
import { AdminChatModelsPanel } from "./AdminChatModelsPanel";
import { DecisionModelsPanel } from "./DecisionModelsPanel";
import { EmbeddingModelsPanel } from "./EmbeddingModelsPanel";
import { GenerationModelsPanel } from "./GenerationModelsPanel";
import { SearchModelsPanel } from "./SearchModelsPanel";
import { VoiceModelsPanel } from "./VoiceModelsPanel";
import styles from "./AdminConfig.module.css";

type SubTab = "chat" | "embedding" | "generation" | "voice" | "decision" | "search";

const SUB_TABS: ReadonlyArray<readonly [SubTab, string]> = [
  ["chat", "对话模型"],
  ["embedding", "向量模型"],
  ["generation", "生成模型"],
  ["voice", "语音模型"],
  ["decision", "决策模型"],
  ["search", "搜索引擎"],
];

const TAB_ICONS: Record<SubTab, IconName> = {
  chat: "chat",
  embedding: "database",
  generation: "spark",
  voice: "mic",
  decision: "sliders",
  search: "search",
};

export function AdminModelsTab({
  onNotice, onError,
}: {
  onNotice: (message: string) => void;
  onError: (message: string) => void;
}) {
  const ct = useAdminModelsT();
  const [params, setParams] = useSearchParams();
  const requested = params.get("sub");
  const sub: SubTab = SUB_TABS.some(([key]) => key === requested)
    ? (requested as SubTab)
    : "chat";
  const setSub = (next: SubTab) => {
    const query = new URLSearchParams(params);
    if (next === "chat") query.delete("sub");
    else query.set("sub", next);
    setParams(query, { replace: true });
  };

  return (
    <div className={styles.page}>
      <Tabs
        ariaLabel={ct("模型配置")}
        variant="page"
        size="lg"
        value={sub}
        onChange={setSub}
        items={SUB_TABS.map(([key, label]) => ({
          key,
          label: (
            <span className={styles.modelTabLabel}>
              <svg viewBox="0 0 24 24" aria-hidden="true">
                <path d={icons[TAB_ICONS[key]]} />
              </svg>
              {ct(label)}
            </span>
          ),
          testId: `admin-model-sub-${key}`,
        }))}
      />
      {sub === "chat" ? (
        <AdminChatModelsPanel onNotice={onNotice} onError={onError} />
      ) : null}
      {sub === "embedding" ? (
        <EmbeddingModelsPanel onNotice={onNotice} onError={onError} />
      ) : null}
      {sub === "generation" ? (
        <GenerationModelsPanel onNotice={onNotice} onError={onError} />
      ) : null}
      {sub === "voice" ? (
        <VoiceModelsPanel onNotice={onNotice} onError={onError} />
      ) : null}
      {sub === "decision" ? (
        <DecisionModelsPanel onNotice={onNotice} onError={onError} />
      ) : null}
      {sub === "search" ? (
        <SearchModelsPanel onNotice={onNotice} onError={onError} />
      ) : null}
    </div>
  );
}
