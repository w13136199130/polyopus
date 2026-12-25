/**
 * D-17 Personalization skills/subagents panel copy catalog.
 *
 * Source-string ids like `chatI18n.ts`; `usePersonalizationSkillsT()`
 * subscribes to locale changes so panels re-render immediately, and
 * `personalizationSkillsText()` is for non-component helpers.
 */
import { useCallback } from "react";
import { getLocale, useLocale, type Locale } from "./i18n";

export const PERSONALIZATION_SKILLS_EN: Record<string, string> = {
  // Skills panel tabs and market categories
  "已安装技能": "Installed skills",
  "内置技能": "Built-in skills",
  "技能市场": "Skill marketplace",
  "技能包": "Skill packs",
  "为你推荐": "Recommended",
  "近期飙升": "Trending",
  "下载热榜": "Top downloads",
  "最近上新": "Newest",

  // Shared skill labels / actions
  "内置": "Built-in",
  "已启用": "Enabled",
  "已停用": "Disabled",
  "已装配": "Attached",
  "暂无描述": "No description",
  "查看详情": "View details",
  "停用": "Disable",
  "启用": "Enable",
  "移除": "Remove",
  "卸载": "Uninstall",
  "名称": "Name",
  "来源": "Source",
  "描述": "Description",
  "状态": "Status",

  // Skill action errors
  "依赖缺失：{list}": "Missing dependencies: {list}",
  "操作失败：{message}": "Operation failed: {message}",
  "操作失败：": "Operation failed: ",
  "操作失败": "Operation failed",

  // Skills panel notices
  "先在卡片上勾选装配，再调整启用状态":
    "Select the skill on its card before changing its enabled state.",
  "已更新草稿，保存装配后生效": "Draft updated; save the assembly to apply.",
  "先装配该技能，再调整启用状态":
    "Attach the skill before changing its enabled state.",
  "已启用内置技能「{name}」": "Enabled built-in skill “{name}”",
  "已停用内置技能「{name}」": "Disabled built-in skill “{name}”",
  "已启用内置技能": "Enabled built-in skill",
  "已停用内置技能": "Disabled built-in skill",
  "已启用技能「{name}」": "Enabled skill “{name}”",
  "已停用技能「{name}」": "Disabled skill “{name}”",
  "已启用技能": "Enabled skill",
  "已停用技能": "Disabled skill",
  "已保存技能装配（{n} 个）": "Saved skill assembly ({n})",
  "保存失败：{message}": "Save failed: {message}",
  "保存失败": "Save failed",
  "已卸载「{name}」": "Uninstalled “{name}”",
  "卸载失败：{message}": "Uninstall failed: {message}",
  "卸载失败": "Uninstall failed",
  "载入技能库…": "Loading skill library…",
  "技能库加载失败": "Failed to load the skill library",
  "请先选择要安装到的专家": "Choose an expert to install the skill for first",
  "已安装「{name}」（{n} 个技能）": "Installed “{name}” ({n} skills)",
  "安装失败：{message}": "Install failed: {message}",
  "安装失败": "Install failed",
  "请先选择专家": "Choose an expert first",

  // Skills expert bar / installed tab
  "专家": "Expert",
  "载入专家…": "Loading experts…",
  "暂无专家，请先在专家页创建": "No experts yet; create one on the Experts page first",
  "技能分区": "Skill sections",
  "搜索技能": "Search skills",
  "搜索已安装技能": "Search installed skills",
  "共 {total} 个技能 · 已装配 {bound} 个": "{total} skills · {bound} attached",
  "共 {total} 个技能 · 已装配到 {name}": "{total} skills · attached to {name}",
  "共 {total} 个技能 · 已装配到未选择专家":
    "{total} skills · not attached to any expert",
  "刷新已安装技能": "Refresh installed skills",
  "刷新": "Refresh",
  "保存装配": "Save assembly",
  "管理技能包": "Manage skill packs",
  "没有匹配的技能": "No matching skills",
  "还没有已安装技能": "No installed skills yet",
  "到「技能市场」安装，或到「技能包」创建技能。":
    "Install from Skill marketplace or create skills in Skill packs.",

  // Built-in tab
  "搜索内置技能": "Search built-in skills",
  "刷新内置技能": "Refresh built-in skills",
  "共 {n} 个内置技能 · 内容只读": "{n} built-in skills · read-only",
  "没有匹配的内置技能": "No matching built-in skills",
  "没有可用内置技能": "No built-in skills available",
  "内置技能随运行时发行，不需要安装。":
    "Built-in skills ship with the runtime; no installation is needed.",

  // Market tab
  "搜索技能名称、描述或分类…": "Search skill name, description or category…",
  "搜索技能市场": "Search skill marketplace",
  "本地技能目录仅展示清单，不包含下载量与热度统计。":
    "The local skill catalog only lists entries and does not include download or trend stats.",
  "正在连接 SkillHub…": "Connecting to SkillHub…",
  "SkillHub 技能市场加载失败": "Failed to load the SkillHub marketplace",
  "SkillHub 暂无可展示条目": "No items to show from SkillHub yet",
  "换个关键词试试。": "Try another keyword.",
  "稍后重试或检查 SkillHub 连接。":
    "Retry later or check the SkillHub connection.",

  // Packs tab
  "共 {n} 个技能包": "{n} skill packs",
  "打开技能库": "Open skill library",
  "还没有技能包": "No skill packs yet",
  "从技能市场安装，或到技能库创建。":
    "Install from the skill marketplace or create one in the skill library.",
  "{n} 个技能": "{n} skills",
  "已共享": "Shared",
  "私有": "Private",

  // Skill detail drawer
  "查看技能": "View skill",
  "关闭": "Close",
  "读取技能…": "Loading skill…",
  "技能详情加载失败": "Failed to load skill details",
  "路径": "Path",
  "启用技能": "Enable skill",
  "技能包 · {name}": "Skill pack · {name}",
  "界面展示": "Display",
  "按界面语言分别填写；未填时回退到技能名称与描述。":
    "Fill in per display language; empty fields fall back to the skill name and description.",
  "界面展示语言": "Display language",
  "中文": "Chinese",
  "展示名称": "Display name",
  "简短描述": "Short description",
  "技能实现内容": "Skill content",
  "技能详情视图": "Skill detail view",
  "预览": "Preview",
  "源码": "Source",
  "从技能市场导入": "Import from skill marketplace",
  "将本地技能目录中的条目添加为新技能包。":
    "Add entries from the local skill catalog as new skill packs.",
  "读取技能市场…": "Loading skill marketplace…",
  "技能市场加载失败": "Failed to load the skill marketplace",
  "还没有配置本地技能目录": "No local skill catalog configured yet",

  // Uninstall dialog
  "从装配中移除": "Remove from assembly",
  "卸载技能": "Uninstall skill",
  "从专家「{expert}」的装配中移除「{skill}」，保存后生效。":
    "Removes “{skill}” from the assembly of expert “{expert}”; takes effect after saving.",
  "从专家「{expert}」卸载「{skill}」。":
    "Uninstalls “{skill}” from expert “{expert}”.",
  "从「{pack}」中移除「{skill}」。": "Removes “{skill}” from “{pack}”.",
  "取消": "Cancel",
  "只从当前专家的装配中移除，保存装配后生效。":
    "Removes only from this expert's assembly; takes effect after saving the assembly.",
  "只会从当前专家移除该技能，其他专家的装配不受影响。":
    "Removes the skill only from this expert; other experts' assemblies are unaffected.",
  "卸载后该技能会从技能包中删除；已装配它的专家需要重新发布后才会生效。":
    "Uninstalling deletes the skill from its pack; experts using it must be republished for the change to take effect.",

  // Subagent editor
  "标识、名称、描述和指令内容都是必填项。":
    "Slug, name, description and instructions are required.",
  "已保存「{name}」": "Saved “{name}”",
  "已创建「{name}」": "Created “{name}”",
  "标识已被占用，换一个 slug 再试。":
    "This slug is already taken; try another one.",
  "编辑子智能体": "Edit subagent",
  "新增子智能体": "New subagent",
  "保存后立即用于该专家的新委派":
    "Applies immediately to new delegations from this expert",
  "保存": "Save",
  "创建": "Create",
  "编辑方式": "Edit mode",
  "表单": "Form",
  "这是保存后的 Markdown 投影，只读；修改请切回「表单」。":
    "This read-only Markdown projection reflects the saved subagent; switch back to Form to edit.",
  "标识（Slug）": "Slug",
  "例如：research-assistant": "For example: research-assistant",
  "仅小写字母、数字、连字符和下划线；创建后不可修改。":
    "Lowercase letters, digits, hyphens and underscores only; cannot be changed after creation.",
  "显示名称": "Display name",
  "简要说明这个子智能体的用途": "Briefly describe what this subagent is for",
  "选择 Emoji": "Choose emoji",
  "用于卡片和委派事件展示。": "Shown on cards and delegation events.",
  "配色": "Color",
  "选择颜色 {color}": "Choose color {color}",
  "指令内容": "Instructions",
  "# 我的子智能体\n\n说明角色、边界和输出格式。":
    "# My subagent\n\nDescribe the role, boundaries and output format.",
  "父专家委派时会把这部分作为子智能体的系统指令。":
    "The parent expert uses this as the subagent's system instructions when delegating.",

  // Subagent detail
  "查看子智能体": "View subagent",
  "已安装到当前专家": "Installed for this expert",
  "目录：{label}": "Category: {label}",
  "安装": "Install",
  "内置目录": "Built-in catalog",

  // Subagent catalog categories
  "通用": "General",
  "工程": "Engineering",
  "设计": "Design",
  "数据": "Data",
  "学术": "Research",
  "市场": "Marketing",
  "产品": "Product",
  "项目管理": "Project management",
  "测试": "Testing",
  "安全": "Security",
  "金融": "Finance",
  "销售": "Sales",
  "人力资源": "HR",
  "法务": "Legal",
  "供应链": "Supply chain",
  "地理信息": "GIS",
  "游戏开发": "Game development",
  "付费媒体": "Paid media",
  "空间计算": "Spatial computing",
  "专项": "Specialized",
  "支持": "Support",
  "运维": "Ops",

  // Subagent panel
  "先选择一个专家，再配置它的子智能体。":
    "Select an expert before configuring its subagents.",
  "已安装「{name}」": "Installed “{name}”",
  "搜索子智能体…": "Search subagents…",
  "子智能体视图": "Subagent views",
  "已安装": "Installed",
  "全部分类": "All categories",
  "载入子智能体…": "Loading subagents…",
  "子智能体加载失败": "Failed to load subagents",
  "没有匹配的子智能体": "No matching subagents",
  "还没有子智能体": "No subagents yet",
  "从「全部分类」安装一个，或用右上角新建。":
    "Install one from All categories or create one with the button above.",
  "目录已更新，点击升级": "Catalog updated; click to upgrade",
  "升级 {name}": "Upgrade {name}",
  "已升级「{name}」到当前目录版本":
    "Upgraded “{name}” to the current catalog version",
  "升级失败：{message}": "Upgrade failed: {message}",
  "升级失败": "Upgrade failed",
  "编辑": "Edit",
  "编辑 {name}": "Edit {name}",
  "删除": "Delete",
  "删除 {name}": "Delete {name}",
  "载入子智能体目录…": "Loading subagent catalog…",
  "子智能体目录加载失败": "Failed to load the subagent catalog",
  "没有匹配的目录条目": "No matching catalog entries",
  "换个分类或关键词试试。": "Try another category or keyword.",
  "查看": "View",
  "删除子智能体": "Delete subagent",
  "删除「{name}」后，所有会话都不能再委派它。":
    "After deleting “{name}”, no chat can delegate to it.",
  "已删除「{name}」": "Deleted “{name}”",
  "删除失败：{message}": "Delete failed: {message}",
  "删除失败": "Delete failed",
  "该操作只影响当前专家；其他专家的子智能体不受影响。":
    "This only affects the current expert; other experts' subagents are unaffected.",
};

export function personalizationSkillsText(
  source: string,
  params?: Record<string, string | number>,
  locale: Locale = getLocale(),
): string {
  let value = locale === "en-US"
    ? (PERSONALIZATION_SKILLS_EN[source] ?? source)
    : source;
  if (!params) return value;
  value = value.replace(/\{(\w+)\}/g, (match, name: string) =>
    params[name] === undefined ? match : String(params[name]));
  return value;
}

export function usePersonalizationSkillsT(): (
  source: string, params?: Record<string, string | number>,
) => string {
  const locale = useLocale();
  return useCallback(
    (source: string, params?: Record<string, string | number>) =>
      personalizationSkillsText(source, params, locale),
    [locale],
  );
}
