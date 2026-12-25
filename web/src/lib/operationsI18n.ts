/**
 * D-17 Automation / Usage / Notifications page-body copy catalog.
 *
 * Uses the Chinese source string as the message id (like `chatI18n.ts`) so
 * page/drawer/toast copy can migrate without churning semantic keys.
 * `useOperationsT()` subscribes to locale changes; non-component helpers use
 * `operationsText()`.
 */
import { useCallback } from "react";
import { getLocale, useLocale, type Locale } from "./i18n";

export const OPERATIONS_EN: Record<string, string> = {
  // Shared actions / states
  "取消": "Cancel",
  "保存": "Save",
  "删除": "Delete",
  "编辑": "Edit",
  "共享": "Share",
  "全部": "All",
  "操作失败": "Operation failed",
  "操作失败，请重试": "Operation failed; please retry",
  "请稍后重试": "Please retry later",

  // Automation page
  "每日科技新闻": "Daily tech news",
  "/polyopus 汇总今天值得关注的科技新闻，按重要性排序并给出链接":
    "/polyopus Summarize today's noteworthy tech news, ordered by importance with links",
  "工作日站会摘要": "Weekday standup summary",
  "/polyopus 整理昨天完成、今天计划和阻塞项，输出三行摘要":
    "/polyopus Summarize what was completed yesterday, today's plan and blockers in three lines",
  "每周发布检查": "Weekly release check",
  "/polyopus 汇总本周发布记录，标出未回滚验证的变更":
    "/polyopus Summarize this week's release notes and flag changes without rollback verification",
  "已立即执行「{name}」": "Ran “{name}” now",
  " · 任务 {id}": " · Task {id}",
  "执行失败：{error}": "Run failed: {error}",
  "未知错误": "Unknown error",
  "任务筛选": "Task filter",
  "{n} 个任务已启用 · 按服务器时区调度":
    "{n} tasks enabled · scheduled in the server timezone",
  "搜索任务名、Cron 或指令": "Search task name, cron or prompt",
  "搜索定时任务": "Search scheduled tasks",
  "载入定时任务…": "Loading scheduled tasks…",
  "定时任务加载失败": "Failed to load scheduled tasks",
  "换个关键词或切换状态筛选。": "Try another keyword or switch the status filter.",
  "定时让专家执行巡检、汇总或提醒；也可以从下面的示例开始。":
    "Schedule experts to run inspections, summaries or reminders; or start from an example below.",
  "清除搜索": "Clear search",
  "创建定时任务": "Create scheduled task",
  "从示例开始": "Start from an example",
  "已更新「{name}」": "Updated “{name}”",
  "已创建「{name}」": "Created “{name}”",
  "已删除「{name}」": "Deleted “{name}”",
  "共享定时任务": "Share scheduled task",
  "仅创建者可设置访问范围；共享后其他成员只读查看，不能启停、编辑或立即执行。":
    "Only the creator can set access; shared members can view read-only and cannot toggle, edit or run it.",
  "删除定时任务": "Delete scheduled task",
  "任务及其历史执行记录会一并删除，此操作不可撤销。":
    "The task and its run history will be deleted; this cannot be undone.",
  "确定删除「{name}」？": "Delete “{name}”?",

  // Cron drawer
  "编辑定时任务": "Edit scheduled task",
  "任务由服务端调度；错过执行时间会在容忍窗口内补跑一次。":
    "Tasks are scheduled by the server; a missed run is retried once within the tolerance window.",
  "基础信息": "Basic info",
  "任务名称 *": "Task name *",
  "例如：每日科技新闻": "For example: Daily tech news",
  "启用任务": "Enable task",
  "创建后默认启用；可在任务行开关暂停。":
    "Enabled by default after creation; pause it with the toggle on the task row.",
  "执行计划": "Schedule",
  "调度方式 *": "Schedule type *",
  "Cron 表达式": "Cron expression",
  "固定间隔": "Fixed interval",
  "单次执行": "One-time run",
  "Cron（分 时 日 月 周）*": "Cron (minute hour day month weekday) *",
  "示例：": "Example: ",
  " 每天 09:00 · ": " daily at 09:00 · ",
  " 每周一 10:00 · ": " every Monday at 10:00 · ",
  " 每 30 分钟": " every 30 minutes",
  "间隔（秒）*": "Interval (seconds) *",
  "3600 = 每小时；86400 = 每天。": "3600 = hourly; 86400 = daily.",
  "执行时间 *": "Run time *",
  "时区": "Timezone",
  "预计：{schedule}": "Estimated: {schedule}",
  "任务内容": "Task content",
  "发送给智能体的指令 *": "Prompt sent to the expert *",
  "任务类型": "Task type",
  "任务类型与发送通道随 v1.1 接入": "Task types and delivery channels arrive in v1.1",
  "文本指令": "Text prompt",
  "每次执行新会话": "New chat for each run",
  "每次执行新会话（v1.1）": "New chat for each run (v1.1)",
  "发送通道": "Delivery channel",
  "发送通道随 v1.1 接入": "Delivery channels arrive in v1.1",
  "控制台（当前）": "Console (current)",

  // Cron job row
  "间隔": "Interval",
  "单次": "Once",
  "已启用": "Enabled",
  "已暂停": "Paused",
  "共享只读": "Shared read-only",
  "上次 {time}": "Last run {time}",
  "下次执行": "Next run",
  "暂停任务": "Pause task",
  "立即执行": "Run now",
  "运行记录": "Run history",

  // Recent runs card
  "最近执行": "Recent runs",
  "选择一个任务查看运行历史": "Select a task to view run history",
  "载入运行记录…": "Loading run history…",
  "运行记录加载失败": "Failed to load run history",
  "还没有运行记录；到点或点「立即执行」后出现。":
    "No runs yet; they appear when scheduled or after clicking Run now.",
  "成功": "Succeeded",
  "运行中": "Running",
  "失败": "Failed",

  // Automation form helpers
  "每 {n} 小时": "Every {n} hours",
  "每 {n} 分钟": "Every {n} minutes",
  "每 {n} 秒": "Every {n} seconds",
  "单次 · {time}": "Once · {time}",
  "每天 {time}": "Daily at {time}",
  "工作日 {time}": "Weekdays at {time}",
  "每周 {dow} {time}": "Weekly on weekday {dow} at {time}",
  "/polyopus 定时任务": "/polyopus scheduled task",
  "任务名称不能为空": "Task name is required",
  "Cron 需要 5 段：分 时 日 月 周":
    "Cron requires 5 fields: minute hour day month weekday",
  "间隔必须大于 0 秒": "Interval must be greater than 0 seconds",
  "单次执行时间需要晚于当前时间": "One-time run must be in the future",
  "发送给智能体的指令不能为空": "Prompt sent to the expert is required",

  // Usage page
  "汇总": "Overview",
  "按天": "By day",
  "按专家": "By expert",
  "按模型": "By model",
  "日期": "Date",
  "专家": "Expert",
  "模型": "Model",
  "轮次": "Turns",
  "输入": "Input",
  "输出": "Output",
  "缓存": "Cached",
  "成本": "Cost",
  "用户": "User",
  "全部用户": "All users",
  "用量视图": "Usage view",
  "全部专家": "All experts",
  "时间范围": "Time range",
  "{n} 天": "{n} days",
  "载入用量…": "Loading usage…",
  "用量加载失败": "Failed to load usage",
  "更新于 {time}": "Updated at {time}",
  "用户维度筛选需要管理员权限": "Filtering by user requires admin permission",
  "最近 {n} 天": "Last {n} days",
  "最近 {n} 天 · {view}": "Last {n} days · {view}",

  // Usage overview
  "其他": "Other",
  "占 {pct}%": "{pct}% of total",
  "命中缓存的输入": "Input served from cache",
  "缓存输入": "Cached input",
  "缓存命中率": "Cache hit rate",
  "缓存 / 输入": "Cached / input",
  "对话轮数": "Chat turns",
  "均值 / 轮": "Average / turn",
  "输入 / 输出": "Input / output",
  "缓存命中": "Cache hits",
  "未缓存": "Uncached",
  "专家分布": "Expert distribution",
  "模型分布": "Model distribution",
  "每日消耗趋势": "Daily consumption trend",
  "按调用日期汇总 · tokens": "Aggregated by call date · tokens",
  "未计价": "Unpriced",

  // Quota messages
  "租户": "Tenant",
  "用户×专家": "User × expert",
  "请求数": "Requests",
  "费用": "Cost",
  "额度窗口即将重置。": "The quota window resets soon.",
  "约 1 小时内重置。": "Resets in about 1 hour.",
  "约 {hours} 小时后重置。": "Resets in about {hours} hours.",
  "无权调用该专家：管理员已将你对此专家的调用额度设为 0。":
    "You cannot call this expert: an admin set your quota for this expert to 0.",
  "（已用 {used} / 上限 {limit}）": " (used {used} / limit {limit})",
  "配额已用尽{detail}{usage}。": "Quota exhausted{detail}{usage}.",
  "：{list}": ": {list}",

  // Notifications
  "任务": "Task",
  "云操作": "Cloud action",
  "导出": "Export",
  "系统": "System",
  "刚刚": "Just now",
  "{n} 分钟前": "{n} minutes ago",
  "已授权；系统推送通道随 v1.1 接入，站内通知不受影响。":
    "Permission granted; system push arrives in v1.1, and in-app notifications are unaffected.",
  "系统通知权限未开启，已降级为站内通知":
    "System notifications are off; falling back to in-app notifications",
  "开启系统通知失败": "Failed to enable system notifications",
  "当前浏览器不支持系统通知 · 已降级为站内通知，不影响接收":
    "This browser does not support system notifications · falling back to in-app notifications; delivery is unaffected",
  "系统通知权限被拒绝 · 已降级为站内通知；可在浏览器站点设置中重新开启":
    "System notification permission was denied · falling back to in-app notifications; re-enable it in browser site settings",
  "系统通知已授权 · 服务端后台推送随 v1.1 接入，站内记录始终保留":
    "System notifications granted · server-side background push arrives in v1.1; in-app records are always kept",
  "系统通知未开启 · 站内通知仍会正常接收":
    "System notifications are off · in-app notifications still arrive normally",
  "开启系统通知": "Enable system notifications",
  "已全部标为已读": "Marked all as read",
  "全部已读": "Mark all read",
  "通知筛选": "Notification filter",
  "未读": "Unread",
  "待我决定": "Needs my decision",
  "{n} 项审批或问题等待处理": "{n} approvals or questions awaiting your decision",
  "没有待你决定的事项；处理完会回到通知流":
    "Nothing needs your decision; resolved items return to the notification stream",
  "去任务页处理": "Go to tasks",
  "载入通知…": "Loading notifications…",
  "通知加载失败": "Failed to load notifications",
  "没有未读通知": "No unread notifications",
  "暂无通知": "No notifications",
  "需要你决定的事项会出现在任务页；这里只做告知。":
    "Items needing your decision appear in Tasks; this page is informational.",
  "任务完成、审批与导出结果会出现在这里。":
    "Task completions, approvals and export results appear here.",
  "查看全部通知": "View all notifications",
  "已标为已读": "Marked as read",
  "标为已读": "Mark as read",
  "已读": "Read",
  "查看关联": "View related",
  "标记已读失败：{error}": "Failed to mark as read: {error}",
  "通知，{n} 条未读": "Notifications, {n} unread",
  "通知": "Notifications",
  "通知列表": "Notification list",
  "去处理 →": "Handle →",
  "{n} 条未读": "{n} unread",
};

export function operationsText(
  source: string,
  params?: Record<string, string | number>,
  locale: Locale = getLocale(),
): string {
  let value = locale === "en-US" ? (OPERATIONS_EN[source] ?? source) : source;
  if (!params) return value;
  value = value.replace(/\{(\w+)\}/g, (match, name: string) =>
    params[name] === undefined ? match : String(params[name]));
  return value;
}

export function useOperationsT(): (
  source: string, params?: Record<string, string | number>,
) => string {
  const locale = useLocale();
  return useCallback(
    (source: string, params?: Record<string, string | number>) =>
      operationsText(source, params, locale),
    [locale],
  );
}
