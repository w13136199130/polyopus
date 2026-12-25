/** Human-readable task text. Reports reach the UI as engine strings such as
 * `执行 completed（1047 tokens / 5457 micros）`; show the state in the active
 * locale and money as money instead of leaking "micros" into cards. */

import { getLocale, t, type MessageKey } from "@/lib/i18n";

const STATE_LABEL: Record<string, MessageKey> = {
  completed: "format.state.completed",
  failed: "format.state.failed",
  blocked: "format.state.blocked",
  waiting: "format.state.waiting",
  waiting_approval: "format.state.waiting_approval",
};

const REPORT = /^执行 (\w+)（(\d+) tokens \/ (\d+) micros）$/;

const FACT_LABEL: Record<string, MessageKey> = {
  total_tokens: "format.fact.totalTokens",
  cost_micros: "format.fact.cost",
};

export function fmtCost(micros?: number | null): string {
  return `¥${((micros ?? 0) / 1_000_000).toFixed(2)}`;
}

export function fmtTokens(tokens: number): string {
  return `${tokens.toLocaleString(getLocale())} tokens`;
}

/** "执行 completed（1047 tokens / 5457 micros）" -> "执行完成 · 1,047 tokens · ¥0.01".
 *
 * `ended` marks an already-finished task: its last report can still say
 * `waiting_approval` when nobody answered in time, which must not read as
 * "still waiting". */
export function formatSummary(
  summary: string | null | undefined,
  ended = false,
): string {
  const locale = getLocale();
  const text = (summary ?? "").trim();
  const match = REPORT.exec(text);
  if (!match) return text;
  if (ended && match[1] === "waiting_approval") {
    return t("format.reportFinished", locale);
  }
  const tokens = Number(match[2]);
  const micros = Number(match[3]);
  const stateKey = STATE_LABEL[match[1]];
  const parts = [
    stateKey
      ? t(stateKey, locale)
      : t("format.stateUnknown", locale, { state: match[1] }),
  ];
  if (tokens > 0) parts.push(fmtTokens(tokens));
  if (micros > 0) parts.push(fmtCost(micros));
  return parts.join(" · ");
}

/** Report facts: known keys get a label and a readable unit. */
export function formatFact(
  key: string,
  value: unknown,
): { label: string; value: string } {
  const locale = getLocale();
  if (key === "total_tokens" && typeof value === "number") {
    return { label: t(FACT_LABEL.total_tokens, locale), value: fmtTokens(value) };
  }
  if (key === "cost_micros" && typeof value === "number") {
    return { label: t(FACT_LABEL.cost_micros, locale), value: fmtCost(value) };
  }
  const known = FACT_LABEL[key];
  return {
    label: known ? t(known, locale) : key,
    value: typeof value === "object" ? JSON.stringify(value) : String(value),
  };
}

interface ApprovalAction {
  tool?: string;
  tool_label?: string;
  args_preview?: string;
}

/** One question line for an approval, prototype style: "是否允许写入 out.txt？". */
export function approvalQuestion(attention: {
  kind: string;
  payload: unknown;
}): string {
  const payload = attention.payload as {
    summary?: string;
    question?: string;
    actions?: ApprovalAction[];
  };
  const action = payload.actions?.[0];
  if (attention.kind === "approval" && action) {
    let args: Record<string, unknown> = {};
    try {
      args = JSON.parse(action.args_preview ?? "{}") as Record<string, unknown>;
    } catch {
      /* truncated preview: fall back to the tool label */
    }
    const locale = getLocale();
    const label = action.tool_label || action.tool || t("format.approvalTool", locale);
    const path = typeof args.path === "string" ? args.path : "";
    if (label === "fs.write" && path) {
      return t("format.approvalWrite", locale, { path });
    }
    if (label === "fs.read" && path) {
      return t("format.approvalRead", locale, { path });
    }
    return t("format.approvalExec", locale, { label });
  }
  return payload.question ?? payload.summary
    ?? t("format.approvalDecision", getLocale());
}

/** Task writes belong to creator/assignee; unowned system tasks to admins. */
export function canWriteTicket(
  row: { ownerId?: string | null; assigneeId?: string | null },
  userId: string | undefined,
  isAdmin: boolean,
): boolean {
  if (!userId) return false;
  const owner = row.ownerId ?? "";
  const assignee = row.assigneeId ?? "";
  return owner === userId || assignee === userId || (!owner && isAdmin);
}

/** A visible task that belongs to someone else and is shared read-only. */
export function isSharedReadOnlyTicket(
  row: { ownerId?: string | null; assigneeId?: string | null },
  userId: string | undefined,
): boolean {
  const owner = row.ownerId ?? "";
  return Boolean(owner && owner !== userId && row.assigneeId !== userId);
}
