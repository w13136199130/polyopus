/** Pure filesystem helpers for the workspace page. */

import { useEffect } from "react";
import type { WorkspaceDoc, WorkspaceEntry } from "@/lib/api/wire";
import { getLocale, type Locale } from "@/lib/i18n";
import { workspaceSettingsText } from "@/lib/workspaceSettingsI18n";
import styles from "./WorkspacePage.module.css";

export const SOURCE_LABELS: Record<WorkspaceDoc["source"], string> = {
  expert_config: "专家配置",
  user_profile: "账号资料",
  memory: "记忆服务",
  unavailable: "尚未接入",
};

export function labelOf(item: WorkspaceEntry): string {
  return displayName(item.path || item.name, item.name);
}

/** Display an upload without its storage hash prefix. */
export function displayName(path: string, fallback = ""): string {
  const name = path.split("/").pop() || fallback;
  if (path.startsWith("uploads/")) return name.replace(/^[0-9a-f]{8}-/, "");
  return name;
}

export const MANAGED_ROOTS = new Set(["outputs", "notes", "uploads"]);

export function joinPath(base: string, name: string): string {
  return base ? `${base}/${name}` : name;
}

export function parentPath(path: string): string {
  const index = path.lastIndexOf("/");
  return index < 0 ? "" : path.slice(0, index);
}

export function leafName(path: string): string {
  return path.split("/").pop() ?? path;
}

export function isManagedRoot(item: WorkspaceEntry): boolean {
  return item.type === "dir"
    && !item.path.includes("/")
    && MANAGED_ROOTS.has(item.path);
}

export function iconsFor(name: string): string {
  const lower = name.toLowerCase();
  if (lower.endsWith(".md")) return styles.fileMd;
  if (lower.endsWith(".json")) return styles.fileJson;
  if (/\.(png|jpe?g|gif|webp|svg)$/.test(lower)) return styles.fileImage;
  if (/\.(csv|tsv|xlsx?|db|sqlite)$/.test(lower)) return styles.fileData;
  return styles.fileText;
}

export function sorted(
  items: WorkspaceEntry[], locale: Locale = getLocale(),
): WorkspaceEntry[] {
  const collator = locale === "en-US" ? "en-US" : "zh-Hans-CN";
  return [...items].sort((left, right) => {
    if (left.type !== right.type) return left.type === "dir" ? -1 : 1;
    return left.name.localeCompare(right.name, collator);
  });
}

export function findEntry(items: WorkspaceEntry[], path: string): WorkspaceEntry | null {
  for (const item of items) {
    if (item.path === path) return item;
    if (item.children?.length) {
      const found = findEntry(item.children, path);
      if (found) return found;
    }
  }
  return null;
}

export function flatFiles(items: WorkspaceEntry[], out: WorkspaceEntry[] = []): WorkspaceEntry[] {
  for (const item of items) {
    if (item.type === "file") out.push(item);
    if (item.children?.length) flatFiles(item.children, out);
    if (out.length >= 500) break;
  }
  return out;
}

export function formatSize(size: number): string {
  if (size < 1024) return `${size}B`;
  if (size < 1024 * 1024) return `${Math.round(size / 102.4) / 10}KB`;
  return `${Math.round(size / 1024 / 102.4) / 10}MB`;
}

export function modifiedLabel(ts: number, locale: Locale = getLocale()): string {
  if (!ts) return "—";
  const date = new Date(ts * 1000);
  return date.toLocaleString(locale === "en-US" ? "en-US" : "zh-CN", {
    year: "numeric", month: "2-digit", day: "2-digit",
    hour: "2-digit", minute: "2-digit",
  });
}

export async function readBase64(file: File): Promise<string> {
  const data = await new Promise<string>((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result ?? ""));
    reader.onerror = () => reject(new Error(workspaceSettingsText("读取文件失败")));
    reader.readAsDataURL(file);
  });
  return data.includes(",") ? data.slice(data.indexOf(",") + 1) : data;
}


export interface Props {
  /** Passed by the chat side panel; the route reads them from the URL. */
  scope?: string;
  label?: string;
  onClose?: () => void;
  /** Side-panel width in px (chat layout); ignored by the route page. */
  width?: number;
  /** Render only the workspace body, for a parent-owned modal header. */
  modal?: boolean;
}

export function useEscapeToClose(onClose: (() => void) | undefined) {
useEffect(() => {
  if (!onClose) return;
  const onKey = (event: KeyboardEvent) => {
    if (event.key === "Escape") onClose();
  };
  window.addEventListener("keydown", onKey);
  return () => window.removeEventListener("keydown", onKey);
}, [onClose]);
}

export function topLevel(paths: string[]): string[] {
    return paths.filter((path) => !paths.some(
      (other) => other !== path && path.startsWith(`${other}/`),
    ));
  }
