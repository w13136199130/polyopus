/**
 * D-17 Personalization page-shell and drawer panel copy catalog.
 *
 * Source-string ids like `chatI18n.ts`; `usePersonalizationShellT()` subscribes
 * to locale changes and `personalizationShellText()` is for non-component
 * helpers.
 */
import { useCallback } from "react";
import { getLocale, useLocale, type Locale } from "./i18n";

export const PERSONALIZATION_SHELL_EN: Record<string, string> = {
  // Page shell
  "技能": "Skills",
  "子智能体": "Subagents",
  "工具": "Tools",
  "插件": "Plugins",
  "知识库": "Knowledge",
  "记忆": "Memory",
  "通道": "Channels",
  "个性化功能": "Personalization modules",
  "专家": "Expert",
  "载入专家…": "Loading experts…",
  "暂无专家，先创建并发布一个专家": "No experts yet; create and publish one first",
  "向左滚动专家": "Scroll experts left",
  "向右滚动专家": "Scroll experts right",
  " · 草稿": " · Draft",
  "新建专家": "New expert",
  "配置操作": "Configuration actions",
  "只读文件视图；修改请到账号设置或记忆页。":
    "Read-only file view; edit it in Account settings or Memory.",
  "返回记忆": "Back to memory",

  // Shared panel states and labels
  "先选择一个专家": "Select an expert first",
  "在页面顶部的专家选择器中选择要配置的专家。":
    "Choose the expert to configure in the selector at the top of the page.",
  "载入…": "Loading…",
  "加载失败": "Failed to load",
  "低风险": "Low risk",
  "中风险": "Medium risk",
  "高风险": "High risk",
  "严重": "Critical",
  "内置": "Built-in",
  "保存失败：{error}": "Save failed: {error}",
  "保存失败": "Save failed",
  "已启用": "Enabled",
  "已停用": "Disabled",
  "未启用": "Not enabled",
  "全部": "All",
  "无": "None",
  "关闭": "Close",
  "取消": "Cancel",
  "重置": "Reset",

  // Tools panel
  "搜索工具": "Search tools",
  "搜索工具名称、key 或说明": "Search tool name, key or description",
  "已启用 {count} / {total}": "Enabled {count} / {total}",
  "全部启用": "Enable all",
  "全部停用": "Disable all",
  "这些开关只影响「{name}」，切换后立即保存；实例管理员未启用的工具不可编辑。":
    "These switches affect only “{name}” and save immediately; tools disabled by the instance admin are not editable.",
  "插件工具运行时未开放，已从可配置列表隐藏。":
    "Plugin tool runtime is unavailable; plugin tools are hidden from the configurable list.",
  "没有匹配的工具": "No matching tools",
  "换个关键词、状态或分类试试。": "Try another keyword, status or category.",
  "暂无说明": "No description",
  "有副作用": "Has side effects",
  "实例未启用": "Disabled at instance level",
  "查看": "View",
  "工具详情": "Tool details",
  "来源 {source}": "Source: {source}",
  "输入参数": "Input parameters",
  "启用 {name}": "Enable {name}",
  "停用 {name}": "Disable {name}",
  "{label}已启用": "{label} enabled",
  "{label}已停用": "{label} disabled",
  "已全部启用": "All enabled",
  "已全部停用": "All disabled",

  // Tool categories and builtin labels (from features/tools/meta.ts)
  "文件与终端": "Files & terminal",
  "规划与子智能体": "Planning & subagents",
  "用户交互": "User interaction",
  "网页与浏览器": "Web & browser",
  "媒体生成": "Media generation",
  "定时任务": "Scheduled tasks",
  "多专家": "Multi-expert",
  "系统": "System",
  "插件工具": "Plugin tools",
  "其他": "Other",
  "列出目录": "List folder",
  "读取文件": "Read file",
  "写入文件": "Write file",
  "编辑文件": "Edit file",
  "删除文件": "Delete file",
  "查找文件": "Find files",
  "搜索内容": "Search content",
  "执行命令": "Run command",
  "推送代码": "Push code",
  "发送请求": "Send request",
  "联网搜索": "Web search",
  "读取网页": "Read webpage",
  "检索记忆": "Search memory",
  "读取记忆": "Read memory",
  "保存记忆": "Save memory",
  "检索知识库": "Search knowledge",
  "列出定时任务": "List cron jobs",
  "查看定时任务": "View cron job",
  "创建定时任务": "Create cron job",
  "更新定时任务": "Update cron job",
  "删除定时任务": "Delete cron job",
  "立即执行定时任务": "Run cron job now",
  "列出专家": "List experts",
  "读取技能": "Read skill",
  "读取产物": "Read artifact",
  "当前时间": "Current time",
  "演示等待": "Demo sleep",
  "子智能体任务": "Subagent task",

  // Plugins panel
  "搜索插件": "Search plugins",
  "搜索插件名称、ID 或工具": "Search plugin name, ID or tool",
  "{n} 个实例插件": "{n} instance plugins",
  "打开插件管理": "Open plugin management",
  "插件由实例统一安装；这里的开关只控制当前专家是否可使用该插件的工具。":
    "Plugins are installed at the instance level; switches here only control whether the current expert can use this plugin's tools.",
  "插件运行时尚未就绪：当前没有可执行插件，工具不会被执行。":
    "Plugin runtime is not ready: there are no executable plugins and tools will not run.",
  "没有匹配的插件": "No matching plugins",
  "还没有安装插件": "No plugins installed yet",
  "换个关键词试试。": "Try another keyword.",
  "到管理台「插件管理」安装后即可配置。":
    "Install one in Admin → Plugin management to configure it here.",
  "已为专家启用「{name}」": "Enabled “{name}” for the expert",
  "已停用专家插件「{name}」": "Disabled plugin “{name}” for the expert",
  "插件开关失败：{error}": "Plugin toggle failed: {error}",
  "插件开关失败": "Plugin toggle failed",
  "已启用实例插件「{name}」": "Enabled instance plugin “{name}”",
  "启用实例失败：{error}": "Failed to enable the instance plugin: {error}",
  "启用实例失败": "Failed to enable the instance plugin",
  "已登记": "Registered",
  "已签名": "Signed",
  "运行时未开放": "Runtime unavailable",
  "{n} 个工具": "{n} tools",
  "未注册工具": "No tools registered",
  "启用实例": "Enable instance plugin",
  "权限 {n} 项": "{n} permissions",

  // Channels panel
  "一个通道只能路由到一个专家；打开表示「{name}」接收该通道消息。":
    "Each channel routes to only one expert; enabling means “{name}” receives its messages.",
  "打开通道管理": "Open channel management",
  "还没有配置通道": "No channels configured yet",
  "当前绑定：{name}": "Currently bound: {name}",
  "绑定 {name}": "Bind {name}",
  "解绑 {name}": "Unbind {name}",

  // Knowledge panel
  "已保存专家默认知识库": "Saved the expert's default knowledge bases",
  "这里是「{name}」的默认知识库；会话内可以临时增删，但不能超出这个范围。":
    "These are the default knowledge bases for “{name}”; chats can add or remove them temporarily, but cannot exceed this set.",
  "打开知识库": "Open knowledge",
  "还没有知识库": "No knowledge bases yet",
  "加入 {name}": "Add {name}",
  "移除 {name}": "Remove {name}",
  "{docs} 文档 · {chunks} 片段": "{docs} docs · {chunks} chunks",
  "保存默认知识库": "Save default knowledge bases",

  // Agent config drawer
  "复制专家装配的技能列表": "Copy skills attached to the expert",
  "复制子智能体定义，同名或同目录条目跳过":
    "Copy subagent definitions; entries with the same name or directory are skipped",
  "复制所有工具的启用状态": "Copy enabled state of all tools",
  "只复制插件注册工具的启用状态":
    "Copy only the enabled state of plugin-registered tools",
  "复制人格偏好": "Copy persona preferences",
  "通道会从源专家转移到目标专家":
    "Channels move from the source expert to the target expert",
  "记忆设置": "Memory settings",
  "复制提取时机/模型，不复制记忆内容":
    "Copy capture timing/model, not memory content",
  "已复制{detail}{warnings}": "Copied{detail}{warnings}",
  "{label} {count} 项": "{label} {count} items",
  "：{parts}": ": {parts}",
  "（没有新增项）": " (no new items)",
  "、": ", ",
  "。{warnings}": ". {warnings}",
  "复制失败": "Copy failed",
  "已重置 {module}（清理 {n} 项）": "Reset {module} ({n} items cleared)",
  "重置失败": "Reset failed",
  "当前专家：{name}": "Current expert: {name}",
  "复制和重置都会立即写入当前专家的配置。":
    "Copy and reset write to the current expert's configuration immediately.",
  "复制配置": "Copy config",
  "重置模块": "Reset modules",
  "生效预览": "Effective preview",
  "没有可复制的来源专家": "No source expert to copy from",
  "至少创建另一个专家后，才能复制配置。":
    "Create at least one more expert before copying configuration.",
  "从哪个专家复制": "Copy from expert",
  "{n} 项": "{n} items",
  "通道只能属于一个专家。复制通道会把它们从「{source}」转移到「{target}」，源专家会解绑。":
    "A channel can belong to only one expert. Copying channels moves them from “{source}” to “{target}” and unbinds the source expert.",
  "复制到「{name}」": "Copy to “{name}”",
  "重置不可撤销。子智能体会恢复到只含内置「通用子智能体」；":
    "Reset cannot be undone. Subagents revert to only the built-in “General subagent”;",
  "工具会恢复为跟随实例默认；通道会全部解绑。":
    "tools follow the instance default; channels are all unbound.",
  "已启用 {n} 个，跟随实例全局开关。":
    "{n} enabled, following the instance-wide switches.",
  "实例已安装插件中，对本专家完全启用的数量。":
    "Number of installed plugins fully enabled for this expert.",
  "未设置": "Not set",
  "已关闭": "Off",
  "回合结束": "At turn end",
  "空闲后": "When idle",
  "固定间隔": "Fixed interval",
  "规则提取": "Rule-based extraction",
  "{state} · {mode} · {model}": "{state} · {mode} · {model}",
  "默认设置": "Default settings",
  "重置{module}？": "Reset {module}?",
  "这会清除「{name}」的{module}配置。":
    "This clears the {module} configuration of “{name}”.",
  "确认重置": "Confirm reset",
  "重置后无法撤销；不会删除记忆内容或专家本身。":
    "Reset cannot be undone; memory content and the expert itself are not deleted.",

  // Profile files panel
  "只读视图": "Read-only view",
  "已复制": "Copied",
  "复制": "Copy",
  "USER.md / MEMORY.md 是": "USER.md / MEMORY.md is a ",
  "用户级只读视图": "user-level read-only view",
  "：由后端文档服务从账号资料与记忆生成，":
    ": generated by the backend document service from account profile and memory,",
  "不按专家共享；修改分别走「账号设置」与「记忆」页。":
    "not shared per expert; edit them on the Account settings and Memory pages respectively.",
  "生成文件视图…": "Generating file view…",
  "文件视图加载失败": "Failed to load file view",

  // Capability summary
  "模型": "Model",
  "连接器": "Connectors",
  "目录": "Catalog",
  "本会话": "This chat",
  "默认开放": "Open by default",
  "专家显式启用": "Explicitly enabled on expert",
  "专家显式关闭": "Explicitly disabled on expert",
  "实例级禁用": "Disabled at instance level",
  "未注册": "Not registered",
  "本会话覆盖": "Overridden in this chat",
  "本会话选择": "Selected in this chat",
  "未选择": "Not selected",
  "已绑定": "Bound",
  "未绑定": "Not bound",
  "不存在": "Missing",
  "实例级下架": "Removed at instance level",
  "未配置": "Not configured",
  "已配置": "Configured",
  "模型不一致": "Model mismatch",
  "不支持逐项解释": "Per-item explanation not supported",
  "默认": "Default",
  "开": "On",
  "关": "Off",
  "能力": "Capability",
  "解释中…": "Explaining…",
  "无法解释该能力": "Unable to explain this capability",
  "状态": "Status",
  "可用": "Available",
  "不可用": "Unavailable",
  "来源": "Source",
  "原因": "Reason",
  "版本": "Version",
  "草稿": "Draft",
  "生效项": "Effective items",
  "载入能力…": "Loading capabilities…",
  "能力信息不可用": "Capability information unavailable",
  "查看本会话的有效能力": "View effective capabilities for this chat",
  "能力 · {status}": "Capabilities · {status}",
  "{n} 覆盖": "{n} overrides",
  "继承": "Inherited",
  "本会话能力": "Chat capabilities",
  "{n} 项来自本会话覆盖，其余继承自专家。":
    "{n} items are overridden in this chat; the rest are inherited from the expert.",
  "全部继承自专家。": "All inherited from the expert.",
  "当前能力": "Current capabilities",
  "{n} 项会话覆盖": "{n} chat overrides",
  "{label}：{value}，来源：{source}": "{label}: {value}, source: {source}",
  "{label}：{source}": "{label}: {source}",
  "{label} · 能力来源": "{label} · Capability source",
};

export function personalizationShellText(
  source: string,
  params?: Record<string, string | number>,
  locale: Locale = getLocale(),
): string {
  let value = locale === "en-US"
    ? (PERSONALIZATION_SHELL_EN[source] ?? source)
    : source;
  if (!params) return value;
  value = value.replace(/\{(\w+)\}/g, (match, name: string) =>
    params[name] === undefined ? match : String(params[name]));
  return value;
}

export function usePersonalizationShellT(): (
  source: string, params?: Record<string, string | number>,
) => string {
  const locale = useLocale();
  return useCallback(
    (source: string, params?: Record<string, string | number>) =>
      personalizationShellText(source, params, locale),
    [locale],
  );
}
