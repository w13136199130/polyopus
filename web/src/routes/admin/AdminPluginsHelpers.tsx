/** Shared helpers and small view pieces for the admin plugins tab. */

import { apiErrorMessage } from "@/lib/api/client";
import type { PluginRow } from "@/lib/api/wire";
import { adminOpsText } from "@/lib/adminOpsI18n";
import { getLocale } from "@/lib/i18n";
import styles from "./AdminPlugins.module.css";

export function messageOf(error: unknown): string {
  return apiErrorMessage(error);
}

export function Icon({ path, size = 16 }: { path: string; size?: number }) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.8"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      <path d={path} />
    </svg>
  );
}

export function isEnabled(plugin: PluginRow): boolean {
  return plugin.status === "ready" || plugin.status === "enabled";
}

export function statusText(plugin: PluginRow): string {
  if (plugin.revoked) return adminOpsText("已撤销");
  if (plugin.status === "failed") return adminOpsText("加载失败");
  if (!isEnabled(plugin)) return adminOpsText("已停用");
  return plugin.runtimeReady ? adminOpsText("已加载") : adminOpsText("已登记");
}

export const PERMISSION_LABELS: Record<string, string> = {
  network: "网络访问",
  "tools:call": "调用插件工具",
};

export function permissionLabel(code: string): string {
  return adminOpsText(PERMISSION_LABELS[code] ?? code);
}

export function formatInstalledAt(timestamp: number): string {
  if (!timestamp) return "—";
  return new Date(timestamp * 1000).toLocaleString(
    getLocale() === "en-US" ? "en-US" : "zh-CN",
    {
      year: "numeric", month: "2-digit", day: "2-digit",
      hour: "2-digit", minute: "2-digit",
    },
  );
}

export function PluginIcon({
  icon, color, size = "md",
}: {
  icon?: string;
  color?: string;
  size?: "sm" | "md" | "lg";
}) {
  return (
    <span
      className={`${styles.pluginIcon} ${styles[`pluginIcon_${size}`]}`}
      style={{ background: color || "#6366f1" }}
      aria-hidden="true"
    >
      {icon || "🧩"}
    </span>
  );
}

export const MANIFEST_HELP = `{
  "id": "my-plugin",
  "name": "我的插件",
  "version": "1.0.0",
  "apiVersion": "2.0",
  "description": "插件说明",
  "category": "工具",
  "permissions": ["tools:call"],
  "runtime": {
    "transport": "stdio",
    "command": "python",
    "args": ["-m", "my_plugin.server"],
    "cwd": ".",
    "timeoutSeconds": 20
  },
  "tools": ["run"]
}`;

export function manifestHelp(): string {
  return MANIFEST_HELP
    .replace('"我的插件"', JSON.stringify(adminOpsText("我的插件")))
    .replace('"插件说明"', JSON.stringify(adminOpsText("插件说明")))
    .replace('"工具"', JSON.stringify(adminOpsText("工具")));
}
