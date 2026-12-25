/** CAP-22b: explain 402/403 quota rejections in user-facing language. */

import { ApiError } from "@/lib/api/client";
import { operationsText } from "@/lib/operationsI18n";

const SCOPE_LABELS: Record<string, string> = {
  tenant: "租户",
  user: "用户",
  user_agent: "用户×专家",
  model: "模型",
};

const METRIC_LABELS: Record<string, string> = {
  requests: "请求数",
  tokens: "Token",
  cost: "费用",
};

function numberDetail(
  details: Record<string, unknown>, key: string,
): number | undefined {
  const value = details[key];
  return typeof value === "number" && Number.isFinite(value) ? value : undefined;
}

export function retryHint(retryAt: unknown, nowMs = Date.now()): string {
  const seconds = typeof retryAt === "number" ? retryAt : Number(retryAt);
  if (!Number.isFinite(seconds) || seconds <= 0) return "";
  const diff = seconds * 1000 - nowMs;
  if (diff <= 0) return operationsText("额度窗口即将重置。");
  const hours = Math.ceil(diff / 3_600_000);
  return hours <= 1
    ? operationsText("约 1 小时内重置。")
    : operationsText("约 {hours} 小时后重置。", { hours });
}

/** null when the error is not a quota rejection. */
export function quotaMessage(error: unknown, nowMs = Date.now()): string | null {
  if (!(error instanceof ApiError)) return null;
  const details = error.details;
  if (error.code === "EXPERT_ACCESS_DENIED") {
    return operationsText("无权调用该专家：管理员已将你对此专家的调用额度设为 0。");
  }
  if (error.code !== "QUOTA_EXCEEDED") return null;
  const scope = String(details.quotaScope ?? details.scope ?? "");
  const metric = String(details.metric ?? "");
  const used = numberDetail(details, "used");
  const limit = numberDetail(details, "limit");
  const scopeLabel = SCOPE_LABELS[scope];
  const metricLabel = METRIC_LABELS[metric];
  const parts = [
    scopeLabel ? operationsText(scopeLabel) : scope,
    metricLabel ? operationsText(metricLabel) : metric,
  ].filter(Boolean);
  const usage = used !== undefined && limit !== undefined
    ? operationsText("（已用 {used} / 上限 {limit}）", { used, limit })
    : "";
  const retry = retryHint(details.retryAt, nowMs);
  return [
    operationsText("配额已用尽{detail}{usage}。", {
      detail: parts.length ? operationsText("：{list}", { list: parts.join(" · ") }) : "",
      usage,
    }),
    retry,
  ].filter(Boolean).join("");
}
