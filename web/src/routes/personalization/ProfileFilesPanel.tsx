/** Read-only USER.md / MEMORY.md view for the signed-in user (phase 3). */

import { useMemo, useState } from "react";
import { Button, Empty, ErrorState, Loading } from "@/components/ui";
import { useSession } from "@/lib/auth/session";
import type { MemoryAtom, MemoryKind } from "@/lib/api/wire";
import { useMemories } from "@/features/memory/api";
import styles from "./PersonalizationPage.module.css";

const KIND_LABELS: Record<MemoryKind, string> = {
  fact: "事实",
  preference: "偏好",
  episode: "经历",
  profile: "画像",
  skill: "技能",
};

function memoryFile(items: MemoryAtom[]): string {
  const lines = [
    "# MEMORY.md",
    "",
    "> 由记忆服务生成（仅 active）；编辑请到「记忆」页。",
    "",
  ];
  if (items.length === 0) {
    lines.push("_暂无记忆。_", "");
    return lines.join("\n");
  }
  for (const kind of Object.keys(KIND_LABELS) as MemoryKind[]) {
    const group = items.filter((item) => item.kind === kind);
    if (!group.length) continue;
    lines.push(`## ${KIND_LABELS[kind]}（${group.length}）`, "");
    for (const item of group) {
      const meta = [`置信 ${item.confidence.toFixed(2)}`, `来源 ${item.source}`];
      lines.push(`- ${item.text}（${meta.join(" · ")}）`);
    }
    lines.push("");
  }
  return lines.join("\n");
}

function userFile(user: ReturnType<typeof useSession>["user"]): string {
  const prefs = Object.entries(user?.notificationPrefs ?? {})
    .map(([key, value]) => `${key}=${value ? "开" : "关"}`)
    .join("，");
  return [
    "# USER.md",
    "",
    "> 由账号资料生成；修改请到「设置 → 账号」。",
    "",
    `- 用户名：${user?.username ?? "—"}`,
    `- 显示名：${user?.displayName ?? "—"}`,
    `- 租户：${user?.tenantId ?? "—"}`,
    `- 角色：${(user?.roles ?? []).join("、") || "—"}`,
    `- 通知偏好：${prefs || "默认"}`,
    "",
  ].join("\n");
}

function FileCard({ name, content }: { name: string; content: string }) {
  const [copied, setCopied] = useState(false);
  function copy() {
    if (!navigator.clipboard) return;
    void navigator.clipboard.writeText(content).then(() => {
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1_500);
    });
  }
  return (
    <article className={styles.fileCard} data-testid={`profile-file-${name}`}>
      <div className={styles.fileCardHead}>
        <b>{name}</b>
        <span className={styles.fileNote}>只读视图</span>
        <span className={styles.spacer} />
        <Button size="sm" variant="ghost" onClick={copy}>
          {copied ? "已复制" : "复制"}
        </Button>
      </div>
      <pre className={styles.filePre}>{content}</pre>
    </article>
  );
}

export function ProfileFilesPanel() {
  const { user } = useSession();
  const query = useMemories({ status: "active" });
  const items = useMemo(
    () => (query.data?.items ?? []).filter((item) => item.status === "active"),
    [query.data],
  );

  return (
    <div className={styles.panel}>
      <div className={styles.panelNote}>
        USER.md / MEMORY.md 是<b>用户级只读视图</b>：账号资料与记忆服务生成，
        不按专家共享；修改分别走「账号设置」与「记忆」页。
      </div>
      {query.isLoading ? (
        <Loading label="生成文件视图…" />
      ) : query.isError ? (
        <ErrorState message="记忆加载失败" onRetry={() => void query.refetch()} />
      ) : (
        <div className={styles.filesGrid} data-testid="profile-files">
          {user ? <FileCard name="USER.md" content={userFile(user)} /> : (
            <Empty title="未登录" hint="登录后生成用户级文件视图。" />
          )}
          <FileCard name="MEMORY.md" content={memoryFile(items)} />
        </div>
      )}
    </div>
  );
}
