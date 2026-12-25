import type { HttpsCheckResult } from "@/lib/api/wire";
import { adminOpsText } from "@/lib/adminOpsI18n";
import styles from "./AdminApp.module.css";

export type SubTab =
  | "env"
  | "observability"
  | "backup"
  | "https"
  | "captcha"
  | "passkeys"
  | "appconfig"
  | "updates";

export const SUB_TABS: ReadonlyArray<readonly [SubTab, string]> = [
  ["env", "环境变量"],
  ["observability", "可观测"],
  ["backup", "备份与恢复"],
  ["https", "HTTPS"],
  ["captcha", "登录验证码"],
  ["passkeys", "通行密钥"],
  ["appconfig", "应用配置"],
  ["updates", "应用更新"],
];

export const ICONS: Record<SubTab, string> = {
  env: "M12 22a10 10 0 1 0 0-20 10 10 0 0 0 0 20zM2 12h20M12 2a15 15 0 0 1 0 20 15 15 0 0 1 0-20",
  observability: "M22 12h-4l-3 9L9 3l-3 9H2",
  backup: "M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z",
  https: "M6 11h12v10H6zM8 11V7a4 4 0 0 1 8 0v4",
  captcha: "M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10zM9 12l2 2 4-4",
  passkeys: "M21 2l-2 2m-7.61 7.61a5.5 5.5 0 1 1-7.78 7.78 5.5 5.5 0 0 1 7.78-7.78zM15.5 7.5 19 4l3 3-3.5 3.5",
  appconfig: "M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8zM14 2v6h6M8 13h8M8 17h6",
  updates: "M21 12a9 9 0 1 1-9-9c2.52 0 4.93 1 6.74 2.74L21 8M21 3v5h-5",
};

export const ICON_EYE = "M1 12s4-8 11-8 11 8 11 8-4 8-11 8S1 12 1 12zM12 9a3 3 0 1 0 0 6 3 3 0 0 0 0-6z";
export const ICON_EYE_OFF = "M17.94 17.94A10.07 10.07 0 0 1 12 20c-7 0-11-8-11-8a18.45 18.45 0 0 1 5.06-5.94M9.9 4.24A9.12 9.12 0 0 1 12 4c7 0 11 8 11 8a18.5 18.5 0 0 1-2.16 3.19m-6.72-1.07a3 3 0 1 1-4.24-4.24M1 1l22 22";
export const ICON_EDIT = "M12 20h9M16.5 3.5a2.12 2.12 0 0 1 3 3L7 19l-4 1 1-4z";
export const ICON_TRASH = "M3 6h18M8 6V4h8v2M6 6l1 15h10l1-15M10 11v6M14 11v6";
export const ICON_KEY = "M21 2l-2 2m-7.61 7.61a5.5 5.5 0 1 1-7.78 7.78 5.5 5.5 0 0 1 7.78-7.78zM15.5 7.5 19 4l3 3-3.5 3.5";
export const ICON_INFO = "M12 22a10 10 0 1 0 0-20 10 10 0 0 0 0 20zM12 16v-4M12 8h.01";
export const ICON_REFRESH = "M21 12a9 9 0 1 1-9-9c2.52 0 4.93 1 6.74 2.74L21 8M21 3v5h-5";
export const ICON_SPARK = "M12 3l1.9 5.1L19 10l-5.1 1.9L12 17l-1.9-5.1L5 10l5.1-1.9L12 3z";

export function SvgIcon({ path, size = 15 }: { path: string; size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none"
      stroke="currentColor" strokeWidth="1.8" strokeLinecap="round"
      strokeLinejoin="round" aria-hidden="true">
      <path d={path} />
    </svg>
  );
}

export function messageOf(error: unknown): string {
  return error instanceof Error ? error.message : adminOpsText("操作失败");
}

export const CAPTCHA_OPTIONS: Array<[string, string]> = [
  ["default", "默认"],
  ["tencent", "腾讯云验证码"],
  ["turnstile", "Cloudflare Turnstile"],
  ["hcaptcha", "hCaptcha"],
  ["recaptcha", "reCAPTCHA v3"],
  ["geetest", "极验行为验证 v4"],
];

export const DEFAULT_HTTPS_STEPS: HttpsCheckResult["steps"] = [
  { id: "check", label: "检查", status: "pending", detail: "等待运行检查" },
  { id: "dns", label: "挑战", status: "pending", detail: "等待运行检查" },
  { id: "issue", label: "签发", status: "pending", detail: "等待运行检查" },
  { id: "install", label: "安装", status: "pending", detail: "等待运行检查" },
  { id: "restart", label: "重启", status: "pending", detail: "等待运行检查" },
  { id: "active", label: "生效", status: "pending", detail: "等待运行检查" },
];

export function TabIntro({
  icon, title, subtitle,
}: {
  icon: string;
  title: string;
  subtitle: React.ReactNode;
}) {
  return (
    <div className={styles.tabIntro}>
      <span className={styles.tabIntroIcon}>
        <SvgIcon path={icon} size={17} />
      </span>
      <div>
        <h2>{title}</h2>
        <p>{subtitle}</p>
      </div>
    </div>
  );
}
