/** P1-07: visible branch inheritance and explicit lost-attachment/snapshot warnings. */

import { useChatT } from "@/lib/chatI18n";
import styles from "./BranchContextNotice.module.css";

interface BranchWarning {
  code?: string;
  name?: string;
  attachmentId?: string;
  reason?: string;
}

interface BranchMeta {
  sourceThreadId?: string;
  agentVersionId?: string | null;
  snapshotInherited?: boolean;
  snapshotStatus?: string;
  summaryInherited?: boolean;
  attachmentsCloned?: number;
  attachmentsReferenced?: number;
  toolEvidenceCopied?: number;
  warnings?: BranchWarning[];
}

export function BranchContextNotice({
  branchMeta,
}: {
  branchMeta?: Record<string, unknown> | null;
}) {
  const ct = useChatT();
  const meta = branchMeta as BranchMeta | null | undefined;
  if (!meta?.sourceThreadId) return null;
  const warnings = Array.isArray(meta.warnings)
    ? meta.warnings.filter((item): item is BranchWarning =>
      Boolean(item && typeof item === "object"))
    : [];
  const snapshotLine = meta.snapshotInherited
    ? ct("已继承源会话摘要。")
    : meta.snapshotStatus === "source_had_no_snapshot"
      ? ct("源会话没有摘要，分支同样没有摘要。")
      : ct("未继承源会话摘要：摘要覆盖范围晚于分支截点。");
  return (
    <div
      className={`${styles.notice} ${warnings.length ? styles.warning : ""}`}
      data-testid="branch-context-notice"
      role={warnings.length ? "alert" : "status"}
    >
      <strong className={styles.title}>{ct("分支上下文")}</strong>
      <span>{snapshotLine}</span>
      {meta.agentVersionId ? (
        <span>{ct("沿用源版本 {version}。", { version: meta.agentVersionId })}</span>
      ) : null}
      <span>
        {ct("继承附件 {cloned}/{referenced} 个，工具证据 {evidence} 条。", {
          cloned: meta.attachmentsCloned ?? 0,
          referenced: meta.attachmentsReferenced ?? 0,
          evidence: meta.toolEvidenceCopied ?? 0,
        })}
      </span>
      {warnings.map((item, index) => (
        <span key={`${item.code ?? "warning"}-${index}`} data-testid="branch-context-warning">
          {item.code === "snapshot_not_inherited"
            ? ct("未继承源会话摘要：摘要覆盖范围晚于分支截点。")
            : ct("分支附件“{name}”未能继承（{reason}），原引用已标记失效。", {
              name: item.name ?? item.attachmentId ?? "file",
              reason: item.reason ?? item.code ?? "invalid",
            })}
        </span>
      ))}
    </div>
  );
}
