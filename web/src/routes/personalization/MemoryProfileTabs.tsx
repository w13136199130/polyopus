import { Button, Empty, ErrorState, Loading } from "@/components/ui";
import type { Dispatch, SetStateAction } from "react";
import type { MemoryAtom } from "@/lib/api/wire";
import { memoryKindLabel } from "@/features/memory/api";
import { usePersonalizationMemoryT } from "@/lib/personalizationMemoryI18n";
import { useWorkspaceDocs, workspaceDoc } from "@/features/workspace/api";
import styles from "./MemoryPanel.module.css";
import {
  KIND_COLORS, KINDS, formatTime,
} from "./MemoryPanelShared";
import type { Tab } from "./MemoryPanelShared";

export function MemoryProfileTab({
  activeItems, setTab,
}: {
  activeItems: MemoryAtom[];
  setTab: Dispatch<SetStateAction<Tab>>;
}) {
  const ct = usePersonalizationMemoryT();
  return (
    <>
      <section className={styles.card}>
        <div className={styles.cardHead}>
          <h3>{ct("关于你")}</h3>
          <span className={styles.cardHint}>
            {ct("长期稳定的偏好与事实，只有生效中的记忆会进入画像。")}
          </span>
        </div>
        {activeItems.length === 0 ? (
          <Empty
            title={ct("还没有可用的用户画像")}
            hint={ct("先新增或采纳一些长期记忆。")}
            action={{ label: ct("去长期记忆"), onClick: () => setTab("longterm") }}
          />
        ) : (
          <div className={styles.profileGroups}>
            {KINDS.map((value) => {
              const group = activeItems.filter((item) => item.kind === value);
              if (!group.length) return null;
              return (
                <section key={value} className={styles.profileGroup}>
                  <div className={styles.profileHead}>
                    <i style={{ background: KIND_COLORS[value] }} />
                    <b>{memoryKindLabel(value)}</b>
                    <span>{ct("{n} 条", { n: group.length })}</span>
                  </div>
                  <div className={styles.stack}>
                    {group.map((item) => (
                      <article key={item.id} className={styles.profileRow}>
                        <p>{item.text}</p>
                        <div className={styles.rowFoot}>
                          <span>{item.source}</span>
                          <span>
                            {ct("置信度 {pct}%", {
                              pct: Math.round(item.confidence * 100),
                            })}
                          </span>
                          <span className={styles.spacer} />
                          <time>{formatTime(item.updatedAt)}</time>
                        </div>
                      </article>
                    ))}
                  </div>
                </section>
              );
            })}
          </div>
        )}
      </section>
    </>
  );
}

export function MemoryStrongTab({
  setTab,
}: {
  setTab: Dispatch<SetStateAction<Tab>>;
}) {
  const ct = usePersonalizationMemoryT();
  const query = useWorkspaceDocs("user");
  const memoryDoc = workspaceDoc(query.data, "MEMORY.md");
  return (
    <>
      <section className={styles.card}>
        <div className={styles.cardHead}>
          <h3>{ct("强记忆（MEMORY.md）")}</h3>
          <span className={styles.cardHint}>
            {ct("每个会话开始时加载一次；这里是后端生成的只读投影，修改请处理具体记忆条目。")}
          </span>
          <span className={styles.spacer} />
          <Button
            size="sm"
            variant="outline"
            onClick={() => setTab("longterm")}
          >
            {ct("编辑记忆")}
          </Button>
        </div>
        {query.isLoading ? (
          <Loading label={ct("生成 MEMORY.md…")} />
        ) : query.isError ? (
          <ErrorState
            message={ct("MEMORY.md 加载失败")}
            onRetry={() => void query.refetch()}
          />
        ) : (
          <pre
            className={styles.filePre}
            data-testid="profile-file-MEMORY.md"
          >
            {memoryDoc?.content ?? ""}
          </pre>
        )}
      </section>
    </>
  );
}

export function MemoryUserFileTab() {
  const ct = usePersonalizationMemoryT();
  const query = useWorkspaceDocs("user");
  const userDoc = workspaceDoc(query.data, "USER.md");
  return (
    <>
      <section className={styles.card}>
        <div className={styles.cardHead}>
          <h3>{ct("用户档案（USER.md）")}</h3>
          <span className={styles.cardHint}>
            {ct("账号级只读视图，不按专家共享；修改请到账号设置。")}
          </span>
        </div>
        {query.isLoading ? (
          <Loading label={ct("生成 USER.md…")} />
        ) : query.isError ? (
          <ErrorState
            message={ct("USER.md 加载失败")}
            onRetry={() => void query.refetch()}
          />
        ) : (
          <pre
            className={styles.filePre}
            data-testid="profile-file-USER.md"
          >
            {userDoc?.content ?? ""}
          </pre>
        )}
      </section>
    </>
  );
}
