/**
 * D-17 shared UI component default copy catalog.
 *
 * Shared components (dialogs, states, toasts, toggles…) have short default
 * labels, aria names and fallbacks used across every page. Following
 * `chatI18n.ts`, the Chinese source string is the message id (with `{name}`
 * placeholders for interpolation). `useSharedUiT()` subscribes to locale
 * changes so components re-render immediately; non-component helpers use
 * `sharedUiText()`.
 */
import { useCallback } from "react";
import { getLocale, useLocale, type Locale } from "./i18n";

export const SHARED_UI_EN: Record<string, string> = {
  "关闭": "Close",
  "页面出错了": "Page error",
  "重试": "Retry",
  "没有权限": "Access denied",
  "你没有访问此页面的权限。如需申请，请联系管理员。":
    "You do not have permission to access this page. Contact an administrator to request access.",
  "出错了": "Something went wrong",
  "分布": "Distribution",
  "操作成功": "Success",
  "操作失败": "Operation failed",
  "需要注意": "Attention",
  "提示": "Notice",
  "{heading}：{message}，点击关闭": "{heading}: {message}. Click to close",
  "关闭提示": "Close notification",
  "卡片": "Cards",
  "表格": "Table",
  "视图": "View",
  "加载中…": "Loading…",
  "连接中断，正在重连…": "Connection lost, reconnecting…",
  "关键指标": "Key metrics",
  "未知错误": "Unknown error",
  "载入页面…": "Loading page…",
};

export function sharedUiText(
  source: string,
  params?: Record<string, string | number>,
  locale: Locale = getLocale(),
): string {
  let value = locale === "en-US" ? (SHARED_UI_EN[source] ?? source) : source;
  if (!params) return value;
  value = value.replace(/\{(\w+)\}/g, (match, name: string) =>
    params[name] === undefined ? match : String(params[name]));
  return value;
}

export function useSharedUiT(): (
  source: string, params?: Record<string, string | number>,
) => string {
  const locale = useLocale();
  return useCallback(
    (source: string, params?: Record<string, string | number>) =>
      sharedUiText(source, params, locale),
    [locale],
  );
}
