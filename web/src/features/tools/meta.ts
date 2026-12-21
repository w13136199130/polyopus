/** Shared builtin tool metadata (P2-12): labels, icons, categories, ordering. */

export interface ToolMeta {
  label: string;
  icon: string;
  category: string;
}

export const TOOL_CATEGORY_ORDER = [
  "文件与终端", "规划与子智能体", "用户交互", "网页与浏览器",
  "媒体生成", "记忆", "定时任务", "系统", "插件工具", "其他",
] as const;

export const TOOL_ORDER = [
  "fs.list", "fs.read", "fs.write", "fs.edit", "fs.glob", "fs.grep",
  "time.now", "demo.sleep",
] as const;

export const TOOL_META: Record<string, ToolMeta> = {
  "fs.list": { label: "列出目录", icon: "📂", category: "文件与终端" },
  "fs.read": { label: "读取文件", icon: "📄", category: "文件与终端" },
  "fs.write": { label: "写入文件", icon: "✏️", category: "文件与终端" },
  "fs.edit": { label: "编辑文件", icon: "📝", category: "文件与终端" },
  "fs.glob": { label: "查找文件", icon: "🔍", category: "文件与终端" },
  "fs.grep": { label: "搜索内容", icon: "🔎", category: "文件与终端" },
  "web.search": { label: "联网搜索", icon: "🌐", category: "网页与浏览器" },
  "time.now": { label: "当前时间", icon: "🕒", category: "系统" },
  "demo.sleep": { label: "演示等待", icon: "⏱️", category: "系统" },
  "demo_sleep": { label: "演示等待", icon: "⏱️", category: "系统" },
  subagent: { label: "子智能体任务", icon: "👥", category: "规划与子智能体" },
  "subagent.delegate": { label: "子智能体任务", icon: "👥", category: "规划与子智能体" },
};

export const TOOL_LABELS: Record<string, string> = Object.fromEntries(
  Object.entries(TOOL_META).map(([key, meta]) => [key, meta.label]),
);

export function toolMeta(
  toolKey: string,
  source: string,
): { label: string; icon: string; category: string } {
  const known = TOOL_META[toolKey];
  return known ?? {
    label: toolKey,
    icon: source === "builtin" ? "🔧" : "🧩",
    category: source === "builtin" ? "其他" : "插件工具",
  };
}

export function toolOrderRank(toolKey: string): number {
  const index = (TOOL_ORDER as readonly string[]).indexOf(toolKey);
  return index < 0 ? TOOL_ORDER.length : index;
}

export function categoryRank(name: string): number {
  const index = (TOOL_CATEGORY_ORDER as readonly string[]).indexOf(name);
  return index < 0 ? TOOL_CATEGORY_ORDER.length : index;
}

export function toolDisplay(tool: {
  toolKey: string;
  description?: string;
}): { label: string; id: string } {
  const known = TOOL_LABELS[tool.toolKey];
  if (known) return { label: known, id: tool.toolKey };
  if (tool.toolKey.startsWith("plugin.")) {
    const parts = tool.toolKey.split(".");
    const plugin = parts[1] || "plugin";
    const action = parts.slice(2).join(".") || "tool";
    return { label: `插件工具 · ${plugin}`, id: action };
  }
  return {
    label: tool.description || tool.toolKey,
    id: tool.toolKey,
  };
}
