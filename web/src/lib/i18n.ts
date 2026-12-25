/**
 * D-17: locale state + key-based UI copy for shell/navigation/login.
 *
 * `zh-CN` and `en-US` share one key tree (parity is enforced by TS + tests);
 * missing keys fall back to English with a console warning, never a bare key.
 * `data-locale` / `<html lang>` carry the active locale for CSS and a11y.
 */
import { useCallback, useSyncExternalStore } from "react";
import { PAGE_EN, PAGE_ZH } from "./pageI18n";
import { TASK_EN, TASK_ZH } from "./taskI18n";
import { SHARED_EN, SHARED_ZH } from "./sharedI18n";

export type Locale = "zh-CN" | "en-US";
export type ShortLocale = "zh" | "en";

export const LOCALE_STORAGE_KEY = "poly:locale";
export const SUPPORTED_LOCALES: readonly Locale[] = ["zh-CN", "en-US"];
export const DEFAULT_LOCALE: Locale = "zh-CN";

const ZH = {
  ...PAGE_ZH,
  ...TASK_ZH,
  ...SHARED_ZH,
  "nav.group.setup": "设置",
  "nav.group.control": "控制",
  "nav.group.admin": "管理",
  "nav.main": "主导航",
  "nav.planned": "规划中",
  "nav.pendingCount": "{n} 条待决定",
  "nav.chat": "对话",
  "nav.tasks": "任务",
  "nav.inbox": "收件箱",
  "nav.agents": "专家",
  "nav.automation": "自动化",
  "nav.usage": "Token 统计",
  "nav.personalization": "个性化",
  "nav.channels": "通道",
  "nav.connections": "连接器",
  "nav.skills": "技能包",
  "nav.knowledge": "知识库",
  "nav.bridge": "云端协同",
  "nav.workbench": "工作台",
  "nav.remote": "远程桌面",
  "nav.acp": "智能体协作",
  "nav.admin.users": "用户管理",
  "nav.admin.models": "模型配置",
  "nav.admin.storage": "存储管理",
  "nav.admin.plugins": "插件管理",
  "nav.admin.security": "安全防护",
  "nav.admin.app": "应用设置",
  "nav.more": "更多",
  "nav.moreLabel": "更多导航",
  "nav.mobileLabel": "移动端导航",
  "nav.all": "全部功能",
  "shell.loading": "加载中…",
  "shell.pageLoading": "载入页面…",
  "shell.brandSub": "v1.0 底座",
  "shell.collapse": "折叠侧栏",
  "shell.expand": "展开侧栏",
  "shell.railToggle": "展开或收起会话列表",
  "shell.paletteLabel": "命令面板",
  "shell.paletteSearch": "搜索页面或动作…",
  "shell.paletteEmpty": "没有匹配的命令",
  "shell.paletteFooter": "选择 / 打开 / 关闭",
  "shell.newChat": "新建对话",
  "shell.newChatHint": "从空白或当前专家开始",
  "shell.notifications": "通知",
  "shell.notificationsHint": "站内通知中心",
  "shell.settingsHint": "外观与账号",
  "account.menu": "账户菜单",
  "account.personal": "个人账户",
  "account.settings": "个人设置",
  "account.admin": "管理控制台",
  "account.theme": "切换明暗主题",
  "account.language": "切换语言",
  "account.languageTo": "English",
  "account.languageToBack": "中文",
  "account.logout": "退出登录",
  "role.admin": "管理员",
  "role.auditor": "只读审计",
  "role.member": "成员",
  "login.title": "PolyOpus",
  "login.subtitle": "本地多智能体工作台",
  "login.formLabel": "登录",
  "login.username": "用户名",
  "login.password": "密码",
  "login.mfa": "MFA 验证码",
  "login.mfaPlaceholder": "6 位动态码或恢复码",
  "login.submit": "登录",
  "login.submitting": "登录中…",
  "login.verify": "验证并登录",
  "login.switchAccount": "使用其他账号",
  "login.errMfaRequired": "请输入 MFA 验证码或恢复码",
  "login.errMfaInvalid": "验证码错误或已过期",
  "login.errMfaPrompt": "该账号已启用 MFA，请输入验证码或恢复码",
  "login.errLocked": "登录失败次数过多，请 {seconds} 秒后重试",
  "login.errLockedNoSeconds": "登录失败次数过多，请稍后重试",
  "login.errCredentials": "账号或密码错误",
  "login.errGeneric": "登录失败：{message}",
  "common.close": "关闭",
  "common.open": "打开",
  "common.choose": "选择",
} as const;

export type MessageKey = keyof typeof ZH;

const EN: Record<MessageKey, string> = {
  ...PAGE_EN,
  ...TASK_EN,
  ...SHARED_EN,
  "nav.group.setup": "Setup",
  "nav.group.control": "Control",
  "nav.group.admin": "Admin",
  "nav.main": "Main navigation",
  "nav.planned": "Planned",
  "nav.pendingCount": "{n} pending decisions",
  "nav.chat": "Chat",
  "nav.tasks": "Tasks",
  "nav.inbox": "Inbox",
  "nav.agents": "Experts",
  "nav.automation": "Automation",
  "nav.usage": "Token usage",
  "nav.personalization": "Personalization",
  "nav.channels": "Channels",
  "nav.connections": "Connectors",
  "nav.skills": "Skill packs",
  "nav.knowledge": "Knowledge",
  "nav.bridge": "Cloud sync",
  "nav.workbench": "Workbench",
  "nav.remote": "Remote desktop",
  "nav.acp": "Agent collaboration",
  "nav.admin.users": "Users",
  "nav.admin.models": "Models",
  "nav.admin.storage": "Storage",
  "nav.admin.plugins": "Plugins",
  "nav.admin.security": "Security",
  "nav.admin.app": "App settings",
  "nav.more": "More",
  "nav.moreLabel": "More navigation",
  "nav.mobileLabel": "Mobile navigation",
  "nav.all": "All features",
  "shell.loading": "Loading…",
  "shell.pageLoading": "Loading page…",
  "shell.brandSub": "v1.0 core",
  "shell.collapse": "Collapse sidebar",
  "shell.expand": "Expand sidebar",
  "shell.railToggle": "Show or hide the conversation list",
  "shell.paletteLabel": "Command palette",
  "shell.paletteSearch": "Search pages or actions…",
  "shell.paletteEmpty": "No matching commands",
  "shell.paletteFooter": "Select / Open / Close",
  "shell.newChat": "New chat",
  "shell.newChatHint": "Start blank or with the current expert",
  "shell.notifications": "Notifications",
  "shell.notificationsHint": "In-app notification center",
  "shell.settingsHint": "Appearance and account",
  "account.menu": "Account menu",
  "account.personal": "Personal account",
  "account.settings": "Personal settings",
  "account.admin": "Admin console",
  "account.theme": "Toggle theme",
  "account.language": "Switch language",
  "account.languageTo": "English",
  "account.languageToBack": "中文",
  "account.logout": "Sign out",
  "role.admin": "Admin",
  "role.auditor": "Read-only auditor",
  "role.member": "Member",
  "login.title": "PolyOpus",
  "login.subtitle": "Local multi-agent workspace",
  "login.formLabel": "Sign in",
  "login.username": "Username",
  "login.password": "Password",
  "login.mfa": "MFA code",
  "login.mfaPlaceholder": "6-digit code or recovery code",
  "login.submit": "Sign in",
  "login.submitting": "Signing in…",
  "login.verify": "Verify and sign in",
  "login.switchAccount": "Use another account",
  "login.errMfaRequired": "Enter an MFA code or recovery code",
  "login.errMfaInvalid": "The code is invalid or expired",
  "login.errMfaPrompt": "MFA is enabled for this account; enter a code or recovery code",
  "login.errLocked": "Too many failed attempts; retry in {seconds} seconds",
  "login.errLockedNoSeconds": "Too many failed attempts; try again later",
  "login.errCredentials": "Incorrect username or password",
  "login.errGeneric": "Sign-in failed: {message}",
  "common.close": "Close",
  "common.open": "Open",
  "common.choose": "Select",
};

export const MESSAGES: Record<Locale, Record<MessageKey, string>> = {
  "zh-CN": ZH,
  "en-US": EN,
};

const listeners = new Set<() => void>();

function readStored(): string | null {
  try {
    return localStorage.getItem(LOCALE_STORAGE_KEY);
  } catch {
    return null;
  }
}

export function normalizeLocale(raw: string | null | undefined): Locale | null {
  if (!raw) return null;
  const value = raw.trim().toLowerCase().replace("_", "-");
  if (value === "zh" || value.startsWith("zh-")) return "zh-CN";
  if (value === "en" || value.startsWith("en-")) return "en-US";
  return null;
}

function detectLocale(): Locale {
  return normalizeLocale(readStored()) ?? DEFAULT_LOCALE;
}

let currentLocale: Locale = detectLocale();

export function getLocale(): Locale {
  return currentLocale;
}

export function shortLocale(locale: Locale = currentLocale): ShortLocale {
  return locale.startsWith("zh") ? "zh" : "en";
}

function applyDocumentLocale(locale: Locale): void {
  if (typeof document === "undefined") return;
  document.documentElement.lang = locale;
  document.documentElement.dataset.locale = locale;
}

export function installLocale(): void {
  applyDocumentLocale(currentLocale);
}

export function setLocale(raw: string | null | undefined): Locale {
  const next = normalizeLocale(raw) ?? DEFAULT_LOCALE;
  currentLocale = next;
  try {
    localStorage.setItem(LOCALE_STORAGE_KEY, next);
  } catch {
    /* private mode: locale still applies for this tab */
  }
  applyDocumentLocale(next);
  for (const listener of listeners) listener();
  return next;
}

export function toggleLocale(): Locale {
  return setLocale(currentLocale === "zh-CN" ? "en-US" : "zh-CN");
}

export function subscribeLocale(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

export function useLocale(): Locale {
  return useSyncExternalStore(subscribeLocale, getLocale, getLocale);
}

/** Bound translator hook: re-renders the caller when the locale changes. */
export function useT(): (
  key: MessageKey, params?: Record<string, string | number>,
) => string {
  const locale = useLocale();
  return useCallback(
    (key: MessageKey, params?: Record<string, string | number>) =>
      t(key, locale, params),
    [locale],
  );
}

export function t(
  key: MessageKey,
  locale: Locale = currentLocale,
  params?: Record<string, string | number>,
): string {
  const table = MESSAGES[locale] ?? MESSAGES["en-US"];
  let value = table[key];
  if (!value) {
    console.warn(`[i18n] missing key ${key} for ${locale}`);
    value = MESSAGES["en-US"][key] ?? key;
  }
  if (!params) return value;
  return value.replace(/\{(\w+)\}/g, (_match, name: string) =>
    params[name] === undefined ? "" : String(params[name]));
}

/** Normalize a raw locale for backend label endpoints (`zh`/`en`). */
export function apiLocale(locale: Locale = currentLocale): ShortLocale {
  return shortLocale(locale);
}
