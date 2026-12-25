/** D-17 planned capability page copy generated from contracts/capabilities.json. */
import { getLocale, type Locale } from "./i18n";

export const CAPABILITY_EN: Record<string, string> = {
  "云端协同": "Cloud sync",
  "跨实例共享专家与会话需要控制器和端到端鉴权，随 v1.1 提供。":
    "Cross-instance expert and chat sharing requires a controller and end-to-end authentication; arrives in v1.1.",
  "工作台": "Workbench",
  "工作台聚合视图需要任务/专家数据联动与控制器能力，随 v1.1 提供。":
    "The workbench aggregate view requires linked task/expert data and controller support; arrives in v1.1.",
  "远程桌面": "Remote desktop",
  "服务器/手机远程控制需要配对与串流通道，随 v1.1 提供。":
    "Remote server/mobile control requires pairing and streaming channels; arrives in v1.1.",
  "智能体协作": "Agent collaboration",
  "外部 ACP Runner 的注册、权限与委派随 v1.1 提供。":
    "External ACP Runner registration, permissions and delegation arrive in v1.1.",
};

export function capabilityText(
  source: string,
  locale: Locale = getLocale(),
): string {
  return locale === "en-US" ? (CAPABILITY_EN[source] ?? source) : source;
}
