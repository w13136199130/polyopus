import { useState } from "react";
import { Switch } from "@/components/ui";
import icons, { type IconName } from "@/layouts/icons";
import { apiErrorMessage } from "@/lib/api/client";
import type { QuotaRow, RoleRow } from "@/lib/api/wire";
import { adminUsersText, useAdminUsersT } from "@/lib/adminUsersI18n";
import { AVATAR_PRESETS } from "./userMeta";
import styles from "./AdminUsers.module.css";

export interface NewUserForm {
  username: string;
  displayName: string;
  email: string;
  avatar: string;
  password: string;
  confirm: string;
  role: string;
  tokenEnabled: boolean;
  tokenMillions: string;
  maxAgentsEnabled: boolean;
  maxAgents: string;
}

export interface EditForm {
  displayName: string;
  email: string;
  avatar: string;
  role: string;
  status: string;
  tokenEnabled: boolean;
  tokenMillions: string;
  maxAgentsEnabled: boolean;
  maxAgents: string;
}

export function textToBase64(text: string): string {
  const bytes = new TextEncoder().encode(text);
  let binary = "";
  for (const byte of bytes) binary += String.fromCharCode(byte);
  return btoa(binary);
}

export const EMPTY_NEW_USER: NewUserForm = {
  username: "",
  displayName: "",
  email: "",
  avatar: "",
  password: "",
  confirm: "",
  role: "member",
  tokenEnabled: false,
  tokenMillions: "1",
  maxAgentsEnabled: false,
  maxAgents: "10",
};

export function messageOf(error: unknown): string {
  return apiErrorMessage(error);
}

export function rolePermissions(role: string, roles: RoleRow[]): string[] {
  const row = roles.find((item) => item.name === role);
  return (row?.permissions ?? []).filter((permission) => permission !== "*");
}

async function fileToAvatar(file: File): Promise<string> {
  if (!file.type.startsWith("image/")) throw new Error(adminUsersText("请选择图片文件"));
  if (file.size > 5 * 1024 * 1024) throw new Error(adminUsersText("图片不能超过 5 MB"));
  const url = URL.createObjectURL(file);
  try {
    const image = await new Promise<HTMLImageElement>((resolve, reject) => {
      const img = new Image();
      img.onload = () => resolve(img);
      img.onerror = () => reject(new Error(adminUsersText("图片读取失败")));
      img.src = url;
    });
    const max = 256;
    const scale = Math.min(1, max / Math.max(image.width, image.height));
    const width = Math.max(1, Math.round(image.width * scale));
    const height = Math.max(1, Math.round(image.height * scale));
    const canvas = document.createElement("canvas");
    canvas.width = width;
    canvas.height = height;
    const context = canvas.getContext("2d");
    if (!context) throw new Error(adminUsersText("图片处理失败"));
    context.drawImage(image, 0, 0, width, height);
    return canvas.toDataURL("image/jpeg", 0.82);
  } finally {
    URL.revokeObjectURL(url);
  }
}

export function PasswordField({
  label,
  value,
  onChange,
  testId,
  autoComplete = "new-password",
}: {
  label: string;
  value: string;
  onChange: (next: string) => void;
  testId: string;
  autoComplete?: string;
}) {
  const ct = useAdminUsersT();
  const [visible, setVisible] = useState(false);
  return (
    <label className={styles.field}>
      <span>{label}</span>
      <span className={styles.passwordField}>
        <input
          data-testid={testId}
          required
          type={visible ? "text" : "password"}
          minLength={8}
          autoComplete={autoComplete}
          value={value}
          onChange={(event) => onChange(event.target.value)}
        />
        <button
          type="button"
          className={styles.passwordEye}
          aria-label={visible ? ct("隐藏密码") : ct("显示密码")}
          onClick={() => setVisible((current) => !current)}
        >
          <Glyph name={visible ? "eyeOff" : "eye"} />
        </button>
      </span>
    </label>
  );
}

export function roleTone(name: string): string {
  if (name === "admin") return styles.badgeBlue;
  if (name === "auditor") return styles.badgeAmber;
  return "";
}

export function Glyph({ name, size = 14 }: { name: IconName; size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none"
      stroke="currentColor" strokeWidth="1.8" strokeLinecap="round"
      strokeLinejoin="round" aria-hidden="true">
      <path d={icons[name]} />
    </svg>
  );
}

export function IconButton({
  icon, label, testId, onClick, disabled, danger,
}: {
  icon: IconName;
  label: string;
  testId: string;
  onClick: () => void;
  disabled?: boolean;
  danger?: boolean;
}) {
  return (
    <button
      type="button"
      className={`${styles.iconBtn} ${danger ? styles.iconBtnDanger : ""}`}
      title={label}
      aria-label={label}
      data-testid={testId}
      disabled={disabled}
      onClick={onClick}
    >
      <Glyph name={icon} />
    </button>
  );
}

export function AvatarPicker({
  value,
  onChange,
  testIdPrefix,
  onError,
}: {
  value: string;
  onChange: (next: string) => void;
  testIdPrefix: string;
  onError: (message: string) => void;
}) {
  const ct = useAdminUsersT();
  const uploaded = value.startsWith("data:image/");
  return (
    <div className={styles.avatarPicker} data-testid={`${testIdPrefix}-avatar`}>
      {uploaded ? (
        <img
          src={value}
          alt=""
          className={`${styles.avatarOption} ${styles.avatarSelected}`}
          style={{ objectFit: "cover" }}
        />
      ) : null}
      {AVATAR_PRESETS.map((emoji) => {
        const preset = `emoji:${emoji}`;
        return (
          <button
            key={preset}
            type="button"
            className={`${styles.avatarOption} ${
              value === preset ? styles.avatarSelected : ""
            }`}
            aria-label={ct("头像 {emoji}", { emoji })}
            aria-pressed={value === preset}
            onClick={() => onChange(preset)}
          >
            {emoji}
          </button>
        );
      })}
      <label className={styles.avatarUpload}>
        <Glyph name="upload" />
        {ct("上传")}
        <input
          type="file"
          accept="image/png,image/jpeg,image/webp,image/gif"
          hidden
          data-testid={`${testIdPrefix}-avatar-upload`}
          onChange={async (event) => {
            const file = event.target.files?.[0];
            event.target.value = "";
            if (!file) return;
            try {
              onChange(await fileToAvatar(file));
            } catch (err) {
              onError(messageOf(err));
            }
          }}
        />
      </label>
      <button
        type="button"
        className={styles.avatarClear}
        data-testid={`${testIdPrefix}-avatar-clear`}
        onClick={() => onChange("")}
      >
        {ct("使用默认头像")}
      </button>
      <p className={styles.hint}>
        {ct("可选 PNG、JPG、WebP 或 GIF，不超过 5 MB；上传后自动压缩到 256px。")}
      </p>
    </div>
  );
}

export function TokenLimitField({
  enabled,
  millions,
  onEnabledChange,
  onMillionsChange,
  testIdPrefix,
  hint,
}: {
  enabled: boolean;
  millions: string;
  onEnabledChange: (next: boolean) => void;
  onMillionsChange: (next: string) => void;
  testIdPrefix: string;
  hint?: string;
}) {
  const ct = useAdminUsersT();
  return (
    <div className={styles.field}>
      <span>{ct("Token 使用上限")}</span>
      <div className={styles.tokenField}>
        <Switch
          label={ct("启用 Token 使用上限")}
          testId={`${testIdPrefix}-token-enabled`}
          checked={enabled}
          onChange={onEnabledChange}
        />
        <input
          type="number"
          min="0.1"
          step="0.1"
          inputMode="decimal"
          data-testid={`${testIdPrefix}-token-limit`}
          value={millions}
          disabled={!enabled}
          onChange={(event) => onMillionsChange(event.target.value)}
          aria-label={ct("每月 Token 上限（百万）")}
        />
        <span className={styles.muted}>{ct("百万 tokens / 月")}</span>
      </div>
      <p className={styles.hint}>
        {hint ?? ct("该用户所有专家累计的输入 + 输出 token；关闭表示跟随角色策略，角色也未设置则不限制。")}
      </p>
    </div>
  );
}

export function quotaMillions(quotas: QuotaRow[], userId: string): number | null {
  const row = quotas.find((quota) => (
    quota.scope === "user"
    && quota.scopeId === userId
    && (quota.subjectId ?? "") === ""
    && quota.metric === "tokens"
    && quota.window === "month"
  ));
  return row ? row.limit / 1_000_000 : null;
}
