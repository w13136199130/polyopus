import { useState } from "react";
import { Button } from "@/components/ui";
import type { AttentionItem } from "@/lib/api/wire";
import { getLocale, t, useT, type MessageKey } from "@/lib/i18n";
import styles from "./ApprovalCard.module.css";

interface Props {
  attention: AttentionItem;
  busy: boolean;
  onAnswer: (
    attentionId: string,
    decision: "approve" | "approve_session" | "deny",
  ) => void;
  /** Shared conversation/task: show the approval without allowing a vote. */
  readOnly?: boolean;
}

interface Action {
  tool?: string;
  tool_label?: string;
  source?: string;
  args_preview?: string;
  risk?: string;
}

function summarize(attention: AttentionItem): {
  tool: string;
  toolKey: string;
  source: string;
  preview: string;
  risk: string;
} {
  const payload = attention.payload as {
    summary?: string;
    actions?: Action[];
  };
  const first = payload.actions?.[0];
  const toolKey = first?.tool ?? "";
  // older rows may only carry a summary; never render "unknown tool" noise
  return {
    tool: first?.tool_label || toolKey || payload.summary
      || t("approval.request", getLocale()),
    toolKey,
    source: first?.source ?? "builtin",
    preview: first?.args_preview ?? "",
    risk: first?.risk ?? "high",
  };
}

/** The one argument worth showing on the headline line: a path, a command,
 * or the first short string value. */
function argumentOf(preview: string): string {
  if (!preview) return "";
  try {
    const args = JSON.parse(preview) as Record<string, unknown>;
    for (const key of ["path", "cmd", "command", "city", "query", "url"]) {
      const value = args[key];
      if (typeof value === "string" && value.trim()) return value.trim();
    }
    const first = Object.values(args).find(
      (value) => typeof value === "string" && value.trim(),
    );
    return typeof first === "string" ? first.trim().slice(0, 60) : "";
  } catch {
    /* truncated preview (500 chars): show the head of the raw text */
    return preview.slice(0, 60);
  }
}

function countdown(expiresAt: number): string {
  const seconds = Math.max(0, Math.floor(expiresAt * 1000 - Date.now()) / 1000);
  const minutes = Math.floor(seconds / 60);
  const rest = Math.floor(seconds % 60);
  return `${minutes}:${String(rest).padStart(2, "0")}`;
}

const IMPACT: Record<string, MessageKey> = {
  fs_read: "approval.impact.fsRead",
  "fs.write": "approval.impact.fsWrite",
};

/**
 * Policy-gate pause card (prototype 需要你确认): amber left rule, the tool
 * and its argument on one line, the consequence, then the three decisions.
 */
export function ApprovalCard({ attention, busy, onAnswer, readOnly = false }: Props) {
  const tr = useT();
  const [expanded, setExpanded] = useState(false);
  const { tool, toolKey, source, preview, risk } = summarize(attention);
  const mcp = source === "mcp";
  const subagent = source === "subagent";
  const argument = argumentOf(preview);
  const expiring = attention.expiresAt * 1000 <= Date.now();

  return (
    <div className={styles.wrap}>
      <div className={styles.card} data-testid="approval-card">
        <div className={styles.top}>
          <span className={styles.icon} aria-hidden="true">⚠</span>
          <span className={styles.title}>
            {readOnly ? tr("approval.waitingCreator") : tr("approval.question")}
          </span>
          <span className={styles.timer}>
            {expiring
              ? tr("approval.expiring")
              : tr("approval.remaining", { time: countdown(attention.expiresAt) })}
          </span>
        </div>

        <div className={styles.line}>
          <span className={styles.label}>{tr("approval.tool")}</span>
          <b data-testid="approval-tool-label">{tool}</b>
          {argument ? (
            <>
              <span className={styles.sep}>·</span>
              <code>{argument}</code>
            </>
          ) : null}
          {subagent ? (
            <span className={styles.chip}>{tr("approval.subagent")}</span>
          ) : null}
          {mcp ? (
            <span className={`${styles.chip} ${risk === "low" ? "" : styles.chipAmber}`}>
              {tr("approval.mcp")}
            </span>
          ) : null}
        </div>
        <div className={styles.line}>
          <span className={styles.label}>{tr("approval.impact")}</span>
          <span>
            {IMPACT[toolKey]
              ? tr(IMPACT[toolKey])
              : (mcp
                ? tr("approval.impact.mcp")
                : tr("approval.impact.generic"))}
          </span>
        </div>
        {tool !== toolKey && toolKey ? (
          <div className={styles.line}>
            <span className={styles.label}>{tr("approval.identity")}</span>
            <code>{toolKey}</code>
          </div>
        ) : null}

        {expanded && preview ? <pre className={styles.args}>{preview}</pre> : null}

        <div className={styles.actions}>
          <Button
            size="sm"
            variant="outline"
            data-testid="approval-deny"
            disabled={busy || readOnly}
            onClick={() => onAnswer(attention.attentionId, "deny")}
          >
            {tr("approval.deny")}
          </Button>
          <Button
            size="sm"
            variant="outline"
            data-testid="approval-approve"
            disabled={busy || readOnly}
            onClick={() => onAnswer(attention.attentionId, "approve")}
          >
            {tr("approval.approveOnce")}
          </Button>
          {risk !== "high" && risk !== "critical" ? (
            <Button
              size="sm"
              data-testid="approval-approve-session"
              disabled={busy || readOnly}
              onClick={() => onAnswer(attention.attentionId, "approve_session")}
            >
              {tr("approval.approveSession")}
            </Button>
          ) : null}
          {preview ? (
            <button
              type="button"
              className={styles.toggle}
              onClick={() => setExpanded((value) => !value)}
              aria-expanded={expanded}
            >
              {expanded ? tr("approval.hideArgs") : tr("approval.showArgs")}
            </button>
          ) : null}
        </div>
      </div>
    </div>
  );
}
