/**
 * D-17 Workspace, Settings/theme and dev Kit page-body copy catalog.
 *
 * Uses the Chinese source string as the message id (like `chatI18n.ts`) so
 * page/dialog copy can migrate without churning semantic keys.
 * `useWorkspaceSettingsT()` subscribes to locale changes so callers re-render
 * immediately; non-component helpers use `workspaceSettingsText()`.
 */
import { useCallback } from "react";
import { getLocale, useLocale, type Locale } from "./i18n";

export const WORKSPACE_SETTINGS_EN: Record<string, string> = {
  // Workspace page · files, folders and semantic docs
  "专家配置": "Expert config",
  "账号资料": "Account profile",
  "记忆服务": "Memory service",
  "尚未接入": "Not connected",
  "读取文件失败": "Failed to read file",
  "我的文件": "My files",
  "工作区根目录": "workspace root",
  "、": ", ",
  "已移动 {moved} 项，{failed} 项失败：{names}":
    "Moved {moved} items; {failed} failed: {names}",
  "已移动 {n} 项到 {dest}": "Moved {n} items to {dest}",
  "已删除 {ok} 项，{failed} 项失败": "Deleted {ok} items; {failed} failed",
  "已删除 {n} 项": "Deleted {n} items",
  "已上传 {name} 到 {dir}": "Uploaded {name} to {dir}",
  "上传失败：{error}": "Upload failed: {error}",
  "上传失败": "Upload failed",
  "已创建文件夹 {name}": "Folder {name} created",
  "新建失败：{error}": "Create failed: {error}",
  "新建失败": "Create failed",
  "已重命名为 {name}": "Renamed to {name}",
  "重命名失败：{error}": "Rename failed: {error}",
  "重命名失败": "Rename failed",
  "已删除 {name}": "Deleted {name}",
  "删除失败：{error}": "Delete failed: {error}",
  "删除失败": "Delete failed",
  "已整理 {n} 个文件到 outputs/": "Moved {n} files to outputs/",
  "根目录没有需要整理的文件": "No root files need tidying",
  "整理失败：{error}": "Tidy failed: {error}",
  "整理失败": "Tidy failed",
  "收起": "Collapse",
  "展开": "Expand",
  "工作区目录树": "Workspace tree",
  "工作区": "Workspace",
  "文档": "Documents",
  "读取目录…": "Loading folder…",
  "读取工作区…": "Loading workspace…",
  "工作区加载失败": "Failed to load workspace",
  "预览": "Preview",
  "源码": "Source",
  "去编辑": "Edit",
  "只读": "Read-only",
  "只读投影：内容来自{source}，修改请在来源页面完成。":
    "Read-only projection: content comes from {source}; edit it on the source page.",
  "搜索工作区文件": "Search workspace files",
  "刷新": "Refresh",
  "新建文件夹": "New folder",
  "上传": "Upload",
  "整理": "Tidy",
  "已选 {n} 项 · 可拖到文件夹批量移动":
    "{n} selected · drag onto a folder to move in bulk",
  "取消选择": "Clear selection",
  "删除所选": "Delete selected",
  "搜索“{query}” · {n} 个文件": "Search “{query}” · {n} files",
  "没有匹配的文件": "No matching files",
  "换个关键词试试。": "Try a different keyword.",
  "这个目录是空的": "This folder is empty",
  "工作区是空的": "Workspace is empty",
  "模型产出或上传的文件会出现在这里。":
    "Files produced by the model or uploaded will appear here.",
  "全选": "Select all",
  "名称": "Name",
  "类型": "Type",
  "大小": "Size",
  "修改时间": "Modified",
  "操作": "Actions",
  "选择 {name}": "Select {name}",
  "文件夹": "Folder",
  "文件": "File",
  "预览 {name}": "Preview {name}",
  "重命名": "Rename",
  "重命名 {name}": "Rename {name}",
  "删除": "Delete",
  "删除 {name}": "Delete {name}",
  "仅显示前 500 项。": "Showing the first 500 items only.",
  "整理根目录？": "Tidy root folder?",
  "取消": "Cancel",
  "根目录的普通文件会移动到「outputs/」；重名自动加序号， 历史产物引用会同步更新。目录与隐藏文件保持不变。":
    "Regular files in the root move to outputs/; name conflicts get a numeric suffix and existing artifact references are updated. Directories and hidden files stay unchanged.",
  "创建": "Create",
  "文件夹名称": "Folder name",
  "项目资料": "Project docs",
  "将创建在 {dir} 下。": "Will be created under {dir}.",
  "保存": "Save",
  "删除 {n} 项？": "Delete {n} items?",
  "选中的文件与文件夹会一并删除；文件夹内的内容不可恢复。":
    "The selected files and folders will be deleted together; contents inside folders cannot be recovered.",
  "删除文件夹？": "Delete folder?",
  "删除文件？": "Delete file?",
  "删除「{name}」及其中的全部内容；此操作不可撤销。":
    "Delete “{name}” and all of its contents; this cannot be undone.",
  "删除「{name}」；此操作不可撤销。":
    "Delete “{name}”; this cannot be undone.",
  "个人文件": "Personal files",
  "专家文件": "Expert files",

  // Settings · tabs, groups and notifications
  "外观": "Appearance",
  "通知": "Notifications",
  "快捷键": "Shortcuts",
  "账号": "Account",
  "审批与提问": "Approvals & questions",
  "有人需要你决定时生成站内通知":
    "Send an in-app notification when someone needs your decision",
  "任务结果": "Task results",
  "任务完成、失败或受阻时通知":
    "Notify when a task completes, fails or is blocked",
  "预算告警": "Budget alerts",
  "预算超限导致任务阻塞时通知":
    "Notify when a task is blocked by exceeding its budget",
  "操作失败": "Operation failed",
  "管理员": "Admin",
  "只读审计": "Read-only auditor",
  "成员": "Member",
  "显示名称不能为空": "Display name cannot be empty",
  "显示名称已保存": "Display name saved",
  "请输入 MFA 验证码或恢复码": "Enter an MFA code or recovery code",
  "已重新认证，敏感操作 5 分钟内有效":
    "Re-authenticated; sensitive actions are allowed for 5 minutes",
  "MFA 已启用，恢复码只显示一次":
    "MFA enabled; recovery codes are shown only once",
  "请先重新认证": "Please re-authenticate first",
  "MFA 已关闭": "MFA disabled",
  "API Key 已创建，secret 只显示一次":
    "API key created; the secret is shown only once",
  "显示名称": "Display name",
  "退出登录": "Sign out",
  "设置分区": "Settings sections",

  // Settings · appearance
  "主题": "Theme",
  "浅色 / 深色 / 跟随系统，切换立即生效":
    "Light / dark / system; changes apply immediately",
  "浅色": "Light",
  "深色": "Dark",
  "跟随系统": "System",
  "配色": "Color scheme",
  "与浅色 / 深色独立；自定义色只影响强调色":
    "Independent of light / dark; custom color only changes the accent",
  "科技": "Tech",
  "玫瑰": "Rose",
  "靛蓝": "Indigo",
  "青绿": "Teal",
  "紫罗兰": "Violet",
  "翠绿": "Emerald",
  "琥珀": "Amber",
  "石墨": "Slate",
  "自定义": "Custom",
  "自定义颜色": "Custom color",
  "自定义强调色": "Custom accent color",
  "界面": "Interface",
  "密度会影响全局字号与间距":
    "Density affects global font size and spacing",
  "密度": "Density",
  "默认": "Default",
  "紧凑": "Compact",
  "页面布局": "Page layout",
  "经典模式": "Classic mode",
  "极简模式 · v1.1": "Minimal mode · v1.1",
  "极简模式随 v1.1 开放": "Minimal mode arrives in v1.1",
  "语言": "Language",
  "中文": "Chinese",
  "English UI 随 v1.1 开放": "English UI arrives in v1.1",
  "当前主题与配色下的按钮、标签与进度":
    "Buttons, tags and progress under the current theme and palette",
  "主按钮": "Primary button",
  "次按钮": "Secondary button",
  "危险": "Danger",
  "标签": "Tag",
  "完成": "Done",
  "单点登录": "Single sign-on",
  "将多个登录方式绑定到当前账号；v1.1 开放":
    "Bind multiple sign-in methods to the current account; available in v1.1",
  "飞书": "Feishu",
  "企业微信": "WeCom",
  "钉钉": "DingTalk",
  "未绑定": "Not bound",
  "SSO 绑定随 v1.1 开放": "SSO binding arrives in v1.1",

  // Settings · notifications and shortcuts
  "通知偏好": "Notification preferences",
  "保存到账号；关闭对应类型后不再生成该类站内通知（系统与导出通知始终生成）":
    "Saved to your account; turning a type off stops in-app notifications of that type (system and export notifications are always generated)",
  "审批/提问与任务完成通知由服务端生成；IM 推送渠道留待 v1.1。":
    "Approval/question and task-completion notifications are generated by the server; IM push channels arrive in v1.1.",
  "当前版本固定；自定义快捷键随 v1.1 开放":
    "Fixed in this version; custom shortcuts arrive in v1.1",
  "发送消息": "Send message",
  "输入换行": "Insert newline",
  "关闭弹层 / 菜单": "Close overlay / menu",
  "强制刷新页面": "Force refresh page",

  // Settings · account, security, API keys, export and system
  "个人资料与安全": "Profile and security",
  "用户名": "Username",
  "角色": "Role",
  "用户 ID": "User ID",
  "租户": "Tenant",
  "账户安全": "Account security",
  "MFA：{status}": "MFA: {status}",
  "已启用": "Enabled",
  "未启用": "Disabled",
  "关闭 MFA": "Disable MFA",
  "密钥": "Secret",
  "6 位验证码": "6-digit code",
  "确认启用": "Confirm and enable",
  "绑定 TOTP": "Bind TOTP",
  "恢复码": "Recovery codes",
  "重新认证": "Re-authenticate",
  "step-up 5 分钟，敏感操作前需要":
    "Step-up lasts 5 minutes and is required before sensitive actions",
  "当前密码": "Current password",
  "MFA 验证码": "MFA code",
  "6 位动态码或恢复码": "6-digit code or recovery code",
  "已认证": "Authenticated",
  "未认证": "Not authenticated",
  "{n} 个 · 创建/撤销需要 step-up":
    "{n} items · creating/revoking requires step-up",
  "Secret 只显示一次": "Secret shown only once",
  "载入 Key…": "Loading keys…",
  "Key 加载失败": "Failed to load keys",
  "暂无 API Key": "No API keys yet",
  "撤销": "Revoke",
  "Scopes（逗号分隔）": "Scopes (comma-separated)",
  "创建 Key": "Create key",
  "导出我的数据": "Export my data",
  "JSONL：个人资料、会话、任务与产物清单":
    "JSONL: profile, chats, tasks and artifact list",
  "导出任务已创建：{id}": "Export task created: {id}",
  "排队中…": "Queued…",
  "下载导出文件": "Download export",
  "系统（只读）": "System (read-only)",
  "实例级配置，仅管理员可改":
    "Instance-level configuration; only admins can change it",
  "载入配置…": "Loading settings…",
  "配置加载失败": "Failed to load settings",
  "版本": "Version",
  "模型": "Model",
  "数据目录": "Data directory",
  "审计保留": "Audit retention",
  "未配置": "Not configured",
  "使用 FakeModel 模拟输出（仅开发/测试）":
    "Using FakeModel simulated output (dev/test only)",
  "provider 已配置": "Provider configured",
  "未配置可用模型": "No model configured",
  "仅管理员可见": "Visible to admins only",
  "{n} 天": "{n} days",

  // Dev Kit page
  "V05-06 组件陈列页：Playwright 在 1280/1024 下断言无横向溢出并截图。":
    "V05-06 component gallery: Playwright asserts no horizontal overflow at 1280/1024 and captures screenshots.",
  "按钮": "Buttons",
  "全局提示": "Toasts",
  "对话框与抽屉": "Dialog / Drawer",
  "表格": "Table",
  "页内结构与过滤器": "In-page structure & filters",
  "四态": "Four states",
  "骨架与流式指示": "Skeleton / Streaming indicator",
  "错误边界": "Error boundary",
  "主要": "Primary",
  "次要": "Secondary",
  "幽灵": "Ghost",
  "提交中": "Submitting",
  "禁用": "Disabled",
  "小号": "Small",
  "成功提示": "Success toast",
  "失败提示": "Error toast",
  "警告提示": "Warning toast",
  "信息提示": "Info toast",
  "保存成功": "Saved",
  "保存失败，请重试": "Save failed; please retry",
  "该操作会影响已发布版本": "This action affects published versions",
  "已复制到剪贴板": "Copied to clipboard",
  "打开对话框": "Open dialog",
  "打开抽屉": "Open drawer",
  "确认操作": "Confirm action",
  "对话框说明文字；Esc/遮罩可关闭，焦点被圈在面板内。":
    "Dialog description; Esc or the overlay closes it, and focus stays inside the panel.",
  "知道了": "Got it",
  "对话框内容区。": "Dialog content area.",
  "详情抽屉": "Details drawer",
  "右侧面板；同样具备焦点圈与 Esc 关闭。":
    "Right-side panel; also supports focus trapping and Esc to close.",
  "关闭": "Close",
  "抽屉内容区。": "Drawer content area.",
  "标题": "Title",
  "状态": "Status",
  "修复登录 502": "Fix login 502",
  "检查构建失败": "Check build failure",
  "升级依赖": "Upgrade dependencies",
  "工单示例": "Ticket examples",
  "我的专家": "My experts",
  "我的团队": "My team",
  "发现专家": "Discover experts",
  "专家视图": "Expert views",
  "范围": "Scope",
  "全部": "All",
  "本地": "Local",
  "云端": "Cloud",
  "共 6 个专家": "6 experts",
  "＋ 新建专家": "＋ New expert",
  "近 30 天": "Last 30 days",
  "输入": "Input",
  "输出": "Output",
  "缓存命中率": "Cache hit rate",
  "对话轮数": "Turns",
  "均值/轮": "Avg/turn",
  "成本": "Cost",
  "输入 / 输出": "Input / Output",
  "专家卡": "Expert card",
  "头像、ID、状态/模型/版本": "Avatar, ID, status/model/version",
  "打开 · 试运行 · ⋯": "Open · Test run · ⋯",
  "用 Card 承载列表项或设置块。":
    "Use Card for list items or settings blocks.",
  "空态卡": "Empty-state card",
  "没有数据时的引导": "Guidance when there is no data",
  "还没有内容": "No content yet",
  "创建第一条记录试试。": "Try creating your first record.",
  "还没有工单": "No tickets yet",
  "创建一个 webhook 触发器试试。": "Try creating a webhook trigger.",
  "加载工单失败：HTTP 500": "Failed to load tickets: HTTP 500",
  "子树正常渲染；崩溃时显示可重试的错误卡。":
    "Subtree renders normally; a retryable error card appears on crash.",
};

export function workspaceSettingsText(
  source: string,
  params?: Record<string, string | number>,
  locale: Locale = getLocale(),
): string {
  let value = locale === "en-US" ? (WORKSPACE_SETTINGS_EN[source] ?? source) : source;
  if (!params) return value;
  value = value.replace(/\{(\w+)\}/g, (match, name: string) =>
    params[name] === undefined ? match : String(params[name]));
  return value;
}

export function useWorkspaceSettingsT(): (
  source: string, params?: Record<string, string | number>,
) => string {
  const locale = useLocale();
  return useCallback(
    (source: string, params?: Record<string, string | number>) =>
      workspaceSettingsText(source, params, locale),
    [locale],
  );
}
