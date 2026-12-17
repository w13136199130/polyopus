/** Admin → 应用设置: env vars, observability, backup, HTTPS, captcha,
 * passkeys, read-only runtime config and update instructions. */

import { useEffect, useRef, useState } from "react";
import { useSearchParams } from "react-router";
import { Button, Dialog, ErrorState, Loading, Switch, Tabs } from "@/components/ui";
import { useCan } from "@/lib/auth/permissions";
import type { AppConfigFile, HttpsCheckResult } from "@/lib/api/wire";
import {
  useAdminApp,
  useCheckHttps,
  useCheckUpdate,
  useDeleteEnvVar,
  useRevealEnvVar,
  useRevealObservabilityKey,
  useSaveAppConfig,
  useSaveCaptcha,
  useSaveEnvVar,
  useSaveObservability,
  useSavePasskeys,
  useTestObservability,
  useUpdateEnvVar,
} from "@/features/admin/api";
import { AdminBackupTab } from "./AdminBackupTab";
import styles from "./AdminApp.module.css";

type SubTab =
  | "env"
  | "observability"
  | "backup"
  | "https"
  | "captcha"
  | "passkeys"
  | "appconfig"
  | "updates";

const SUB_TABS: ReadonlyArray<readonly [SubTab, string]> = [
  ["env", "环境变量"],
  ["observability", "可观测"],
  ["backup", "备份与恢复"],
  ["https", "HTTPS"],
  ["captcha", "登录验证码"],
  ["passkeys", "通行密钥"],
  ["appconfig", "应用配置"],
  ["updates", "应用更新"],
];

const ICONS: Record<SubTab, string> = {
  env: "M12 22a10 10 0 1 0 0-20 10 10 0 0 0 0 20zM2 12h20M12 2a15 15 0 0 1 0 20 15 15 0 0 1 0-20",
  observability: "M22 12h-4l-3 9L9 3l-3 9H2",
  backup: "M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z",
  https: "M6 11h12v10H6zM8 11V7a4 4 0 0 1 8 0v4",
  captcha: "M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10zM9 12l2 2 4-4",
  passkeys: "M21 2l-2 2m-7.61 7.61a5.5 5.5 0 1 1-7.78 7.78 5.5 5.5 0 0 1 7.78-7.78zM15.5 7.5 19 4l3 3-3.5 3.5",
  appconfig: "M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8zM14 2v6h6M8 13h8M8 17h6",
  updates: "M21 12a9 9 0 1 1-9-9c2.52 0 4.93 1 6.74 2.74L21 8M21 3v5h-5",
};

const ICON_EYE = "M1 12s4-8 11-8 11 8 11 8-4 8-11 8S1 12 1 12zM12 9a3 3 0 1 0 0 6 3 3 0 0 0 0-6z";
const ICON_EYE_OFF = "M17.94 17.94A10.07 10.07 0 0 1 12 20c-7 0-11-8-11-8a18.45 18.45 0 0 1 5.06-5.94M9.9 4.24A9.12 9.12 0 0 1 12 4c7 0 11 8 11 8a18.5 18.5 0 0 1-2.16 3.19m-6.72-1.07a3 3 0 1 1-4.24-4.24M1 1l22 22";
const ICON_EDIT = "M12 20h9M16.5 3.5a2.12 2.12 0 0 1 3 3L7 19l-4 1 1-4z";
const ICON_TRASH = "M3 6h18M8 6V4h8v2M6 6l1 15h10l1-15M10 11v6M14 11v6";
const ICON_KEY = "M21 2l-2 2m-7.61 7.61a5.5 5.5 0 1 1-7.78 7.78 5.5 5.5 0 0 1 7.78-7.78zM15.5 7.5 19 4l3 3-3.5 3.5";
const ICON_INFO = "M12 22a10 10 0 1 0 0-20 10 10 0 0 0 0 20zM12 16v-4M12 8h.01";
const ICON_REFRESH = "M21 12a9 9 0 1 1-9-9c2.52 0 4.93 1 6.74 2.74L21 8M21 3v5h-5";
const ICON_SPARK = "M12 3l1.9 5.1L19 10l-5.1 1.9L12 17l-1.9-5.1L5 10l5.1-1.9L12 3z";

function SvgIcon({ path, size = 15 }: { path: string; size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none"
      stroke="currentColor" strokeWidth="1.8" strokeLinecap="round"
      strokeLinejoin="round" aria-hidden="true">
      <path d={path} />
    </svg>
  );
}

function messageOf(error: unknown): string {
  return error instanceof Error ? error.message : "操作失败";
}

const CAPTCHA_OPTIONS: Array<[string, string]> = [
  ["default", "默认"],
  ["tencent", "腾讯云验证码"],
  ["turnstile", "Cloudflare Turnstile"],
  ["hcaptcha", "hCaptcha"],
  ["recaptcha", "reCAPTCHA v3"],
  ["geetest", "极验行为验证 v4"],
];

const DEFAULT_HTTPS_STEPS: HttpsCheckResult["steps"] = [
  { id: "check", label: "检查", status: "pending", detail: "等待运行检查" },
  { id: "dns", label: "挑战", status: "pending", detail: "等待运行检查" },
  { id: "issue", label: "签发", status: "pending", detail: "等待运行检查" },
  { id: "install", label: "安装", status: "pending", detail: "等待运行检查" },
  { id: "restart", label: "重启", status: "pending", detail: "等待运行检查" },
  { id: "active", label: "生效", status: "pending", detail: "等待运行检查" },
];

function TabIntro({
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

export function AdminAppTab({
  onNotice, onError,
}: {
  onNotice: (message: string) => void;
  onError: (message: string) => void;
}) {
  const canWrite = useCan("admin:write");
  const query = useAdminApp();
  const createEnv = useSaveEnvVar();
  const updateEnv = useUpdateEnvVar();
  const deleteEnv = useDeleteEnvVar();
  const revealEnv = useRevealEnvVar();
  const saveObservability = useSaveObservability();
  const testObservability = useTestObservability();
  const revealObservability = useRevealObservabilityKey();
  const saveCaptcha = useSaveCaptcha();
  const savePasskeys = useSavePasskeys();
  const checkHttps = useCheckHttps();
  const checkUpdate = useCheckUpdate();
  const saveAppConfig = useSaveAppConfig();

  const [params, setParams] = useSearchParams();
  const subParam = params.get("sub");
  const sub: SubTab = SUB_TABS.some(([key]) => key === subParam)
    ? (subParam as SubTab)
    : "env";
  const setSub = (next: SubTab) => {
    const value = new URLSearchParams(params);
    if (next === "env") value.delete("sub");
    else value.set("sub", next);
    setParams(value, { replace: true });
  };

  const data = query.data;

  const [envDialog, setEnvDialog] = useState<{
    open: boolean;
    editing: string | null;
    name: string;
    value: string;
    secret: boolean;
  }>({ open: false, editing: null, name: "", value: "", secret: false });
  const [revealedEnv, setRevealedEnv] = useState<Record<string, string>>({});
  const [deletingEnv, setDeletingEnv] = useState<string | null>(null);

  const [obsEnabled, setObsEnabled] = useState(false);
  const [obsBaseUrl, setObsBaseUrl] = useState("");
  const [obsPublicKey, setObsPublicKey] = useState("");
  const [obsSecretKey, setObsSecretKey] = useState("");
  const [obsShowKey, setObsShowKey] = useState(false);
  const [obsTestResult, setObsTestResult] = useState<string | null>(null);

  const [captchaProvider, setCaptchaProvider] = useState("default");

  const [domain, setDomain] = useState("");
  const [staging, setStaging] = useState(false);
  const [httpsResult, setHttpsResult] = useState<HttpsCheckResult | null>(null);

  const [passkeyEnabled, setPasskeyEnabled] = useState(false);
  const [rpId, setRpId] = useState("");
  const [rpName, setRpName] = useState("PolyOpus");
  const [originsText, setOriginsText] = useState("");

  const [stableOnly, setStableOnly] = useState(true);

  const [configDraft, setConfigDraft] = useState<AppConfigFile | null>(null);
  const [configText, setConfigText] = useState("");
  const [configError, setConfigError] = useState<string | null>(null);
  const configLinesRef = useRef<HTMLPreElement | null>(null);

  useEffect(() => {
    if (!data) return;
    setObsEnabled(data.observability.enabled);
    setObsBaseUrl(data.observability.baseUrl);
    setObsPublicKey(data.observability.publicKey);
    setObsSecretKey(data.observability.hasSecretKey ? "••••••••" : "");
    setObsShowKey(false);
    setCaptchaProvider(data.captcha.provider);
    setPasskeyEnabled(data.passkeys.loginEnabled);
    setRpId(data.passkeys.rpId);
    setRpName(data.passkeys.rpName);
    setOriginsText(data.passkeys.origins.join("\n"));
    setConfigDraft(data.config.raw);
    setConfigText(JSON.stringify(data.config.raw, null, 2));
    setConfigError(null);
    if (!domain) {
      const publicUrl = String(data.config.deployment.publicBaseUrl || "");
      try {
        setDomain(publicUrl ? new URL(publicUrl).hostname : "");
      } catch {
        setDomain("");
      }
    }
  }, [data, domain]);

  async function saveEnvDialog() {
    const name = envDialog.name.trim();
    const value = envDialog.value;
    if (!name) {
      onError("请填写变量名");
      return;
    }
    try {
      if (envDialog.editing) {
        await updateEnv.mutateAsync({
          name: envDialog.editing,
          ...(value !== "" || !envDialog.secret ? { value } : {}),
          secret: envDialog.secret,
        });
        onNotice(`已更新环境变量 ${name}`);
      } else {
        await createEnv.mutateAsync({ name, value, secret: envDialog.secret });
        onNotice(`已添加环境变量 ${name}`);
      }
      setEnvDialog({ open: false, editing: null, name: "", value: "", secret: false });
    } catch (error) {
      onError(messageOf(error));
    }
  }

  async function toggleRevealEnv(name: string) {
    if (revealedEnv[name] !== undefined) {
      setRevealedEnv((current) => {
        const next = { ...current };
        delete next[name];
        return next;
      });
      return;
    }
    try {
      const result = await revealEnv.mutateAsync(name);
      setRevealedEnv((current) => ({ ...current, [name]: result.value }));
    } catch (error) {
      onError(messageOf(error));
    }
  }

  async function confirmDeleteEnv() {
    if (!deletingEnv) return;
    try {
      await deleteEnv.mutateAsync(deletingEnv);
      onNotice(`已删除环境变量 ${deletingEnv}`);
      setDeletingEnv(null);
    } catch (error) {
      onError(messageOf(error));
    }
  }

  async function toggleObsSecret() {
    if (obsShowKey) {
      setObsShowKey(false);
      return;
    }
    if (obsSecretKey === "••••••••" || (obsSecretKey === "" && data?.observability.hasSecretKey)) {
      try {
        const result = await revealObservability.mutateAsync();
        setObsSecretKey(result.secretKey || "");
      } catch (error) {
        onError(messageOf(error));
        return;
      }
    }
    setObsShowKey(true);
  }

  function saveObs() {
    const secretKey = obsSecretKey && obsSecretKey !== "••••••••"
      ? obsSecretKey
      : undefined;
    saveObservability.mutate(
      {
        enabled: obsEnabled,
        baseUrl: obsBaseUrl.trim(),
        publicKey: obsPublicKey.trim(),
        ...(secretKey !== undefined ? { secretKey } : {}),
      },
      {
        onSuccess: () => {
          onNotice("已保存可观测设置");
          setObsTestResult(null);
        },
        onError: (error) => onError(messageOf(error)),
      },
    );
  }

  function testObs() {
    const secretKey = obsSecretKey && obsSecretKey !== "••••••••"
      ? obsSecretKey
      : undefined;
    testObservability.mutate(
      {
        baseUrl: obsBaseUrl.trim(),
        publicKey: obsPublicKey.trim(),
        ...(secretKey !== undefined ? { secretKey } : {}),
      },
      {
        onSuccess: (result) => {
          setObsTestResult(
            `${result.ok ? "连接成功" : "连接失败"}：${result.message} · ${result.latencyMs}ms`,
          );
          if (result.ok) onNotice(`Langfuse 连接成功 · ${result.latencyMs}ms`);
          else onError(`Langfuse 连接失败：${result.message}`);
        },
        onError: (error) => onError(messageOf(error)),
      },
    );
  }

  function saveCaptchaConfig() {
    saveCaptcha.mutate(captchaProvider, {
      onSuccess: () => onNotice(`已保存登录验证码配置：${
        CAPTCHA_OPTIONS.find(([key]) => key === captchaProvider)?.[1] ?? captchaProvider
      }`),
      onError: (error) => onError(messageOf(error)),
    });
  }

  function fillCurrentSite() {
    const host = window.location.hostname;
    setRpId(host);
    setOriginsText(window.location.origin);
  }

  function savePasskeyConfig() {
    const origins = originsText
      .split(/\r?\n/)
      .map((line) => line.trim())
      .filter(Boolean);
    savePasskeys.mutate(
      {
        loginEnabled: passkeyEnabled,
        rpId: rpId.trim(),
        rpName: rpName.trim() || "PolyOpus",
        origins,
      },
      {
        onSuccess: () => onNotice("已保存通行密钥设置"),
        onError: (error) => onError(messageOf(error)),
      },
    );
  }

  function runHttpsCheck() {
    checkHttps.mutate(
      { domain: domain.trim(), staging },
      {
        onSuccess: (result) => {
          setHttpsResult(result);
          onNotice(result.ok ? "HTTPS 检查通过" : "HTTPS 检查完成，请查看结果");
        },
        onError: (error) => onError(messageOf(error)),
      },
    );
  }

  function runUpdateCheck() {
    checkUpdate.mutate(undefined, {
      onSuccess: (info) => onNotice(
        `当前版本 ${info.currentVersion}；${info.note}`,
      ),
      onError: (error) => onError(messageOf(error)),
    });
  }

  function applyConfig(next: AppConfigFile) {
    setConfigDraft(next);
    setConfigText(JSON.stringify(next, null, 2));
    setConfigError(null);
  }

  function patchConfig(patch: Partial<AppConfigFile>) {
    if (!configDraft) return;
    applyConfig({ ...configDraft, ...patch });
  }

  function patchTls(patch: Partial<AppConfigFile["tls"]>) {
    if (!configDraft) return;
    applyConfig({ ...configDraft, tls: { ...configDraft.tls, ...patch } });
  }

  function patchDatabase(patch: Partial<AppConfigFile["database"]>) {
    if (!configDraft) return;
    applyConfig({
      ...configDraft, database: { ...configDraft.database, ...patch },
    });
  }

  function editConfigText(value: string) {
    setConfigText(value);
    try {
      const parsed = JSON.parse(value) as AppConfigFile;
      if (
        !parsed || typeof parsed !== "object"
        || typeof parsed.tls !== "object" || typeof parsed.database !== "object"
      ) {
        throw new Error("配置必须包含 database 与 tls 对象");
      }
      setConfigDraft(parsed);
      setConfigError(null);
    } catch (error) {
      setConfigError(`JSON 无法解析：${messageOf(error)}`);
    }
  }

  function saveConfig() {
    if (!configDraft) return;
    if (configError) {
      onError(configError);
      return;
    }
    saveAppConfig.mutate(configDraft, {
      onSuccess: (result) => {
        setConfigDraft(result.config.raw);
        setConfigText(JSON.stringify(result.config.raw, null, 2));
        setConfigError(null);
        onNotice("已保存应用配置，重启服务后生效");
      },
      onError: (error) => onError(messageOf(error)),
    });
  }

  async function copyConfigJson() {
    try {
      await navigator.clipboard.writeText(configText);
      onNotice("已复制配置 JSON");
    } catch {
      onError("复制失败，请手动选择文本");
    }
  }

  const configDirty = Boolean(
    configDraft && data
    && JSON.stringify(configDraft) !== JSON.stringify(data.config.raw),
  );
  const configLineNumbers = Array.from(
    { length: Math.max(1, configText.split("\n").length) },
    (_, index) => index + 1,
  ).join("\n");

  const httpsSteps = httpsResult?.steps ?? DEFAULT_HTTPS_STEPS;
  const cfg = configDraft ?? data?.config.raw ?? null;
  const backupDir = data?.config.deployment.dataDir
    ? `${String(data.config.deployment.dataDir).replace(/[\\/]+$/, "")}/backups`
    : undefined;

  return (
    <div className={styles.page} data-testid="admin-app-settings">
      <section className={styles.shell}>
        <div className={styles.tabsBar}>
          <Tabs
            ariaLabel="应用设置"
            value={sub}
            onChange={setSub}
            size="lg"
            items={SUB_TABS.map(([key, label]) => ({
              key,
              testId: `admin-subtab-${key}`,
              label: (
                <span className={styles.tabLabel}>
                  <SvgIcon path={ICONS[key]} size={14} />
                  {label}
                </span>
              ),
            }))}
          />
        </div>

        {sub === "backup" ? (
          <AdminBackupTab
            backupDir={backupDir}
            onNotice={onNotice}
            onError={onError}
          />
        ) : query.isLoading ? (
          <div className={styles.content}><Loading label="载入应用设置…" /></div>
        ) : query.isError || !data ? (
          <div className={styles.content}>
            <ErrorState
              message="应用设置加载失败"
              onRetry={() => void query.refetch()}
            />
          </div>
        ) : (
          <div className={styles.content}>
            {sub === "env" ? (
              <>
                <TabIntro
                  icon={ICONS.env}
                  title="环境变量"
                  subtitle={(
                    <>
                      全局变量加密保存在实例设置中，插件 / MCP 运行时启动时会继承这些变量；
                      单个智能体的变量写入其工作区 <code>.env</code>，执行时覆盖同名全局变量。
                    </>
                  )}
                />
                <div className={styles.envCard}>
                  <div className={styles.envHead}>
                    {data.envVars.length} 变量
                  </div>
                  {data.envVars.length === 0 ? (
                    <div className={styles.envEmpty}>
                      <span className={styles.envEmptyIcon}>
                        <SvgIcon path={ICON_KEY} size={28} />
                      </span>
                      <span>尚未配置环境变量</span>
                    </div>
                  ) : (
                    <table className={styles.envTable}>
                      <thead>
                        <tr>
                          <th>变量名</th>
                          <th>值</th>
                          <th style={{ width: 150 }}>操作</th>
                        </tr>
                      </thead>
                      <tbody>
                        {data.envVars.map((item) => {
                          const revealed = revealedEnv[item.name];
                          const showValue = item.secret
                            ? (revealed !== undefined ? revealed : "••••••••")
                            : item.value;
                          return (
                            <tr key={item.name} data-testid="app-env-row">
                              <td>
                                <span className={styles.envName}>{item.name}</span>
                                {item.secret ? (
                                  <span className={`${styles.badge} ${styles.badge}`}>
                                    加密
                                  </span>
                                ) : null}
                              </td>
                              <td className={styles.envValue}>{showValue || "—"}</td>
                              <td>
                                <div className={styles.envActions}>
                                  {item.secret ? (
                                    <button
                                      type="button"
                                      className={styles.iconBtn}
                                      aria-label={`${revealed !== undefined ? "隐藏" : "查看"} ${item.name}`}
                                      onClick={() => void toggleRevealEnv(item.name)}
                                    >
                                      <SvgIcon
                                        path={revealed !== undefined ? ICON_EYE_OFF : ICON_EYE}
                                        size={14}
                                      />
                                    </button>
                                  ) : null}
                                  <button
                                    type="button"
                                    className={styles.iconBtn}
                                    aria-label={`编辑 ${item.name}`}
                                    data-testid={`app-env-edit-${item.name}`}
                                    onClick={() => setEnvDialog({
                                      open: true,
                                      editing: item.name,
                                      name: item.name,
                                      value: item.secret ? "" : item.value,
                                      secret: item.secret,
                                    })}
                                  >
                                    <SvgIcon path={ICON_EDIT} size={14} />
                                  </button>
                                  <button
                                    type="button"
                                    className={`${styles.iconBtn} ${styles.iconBtnDanger}`}
                                    aria-label={`删除 ${item.name}`}
                                    data-testid={`app-env-delete-${item.name}`}
                                    onClick={() => setDeletingEnv(item.name)}
                                  >
                                    <SvgIcon path={ICON_TRASH} size={14} />
                                  </button>
                                </div>
                              </td>
                            </tr>
                          );
                        })}
                      </tbody>
                    </table>
                  )}
                  <div className={styles.envFoot}>
                    <Button
                      size="sm"
                      variant="outline"
                      data-testid="app-env-add"
                      disabled={!canWrite}
                      onClick={() => setEnvDialog({
                        open: true, editing: null, name: "", value: "", secret: false,
                      })}
                    >
                      ＋ 添加变量
                    </Button>
                  </div>
                </div>
              </>
            ) : null}

            {sub === "observability" ? (
              <>
                <TabIntro
                  icon={ICONS.observability}
                  title="Langfuse"
                  subtitle="将对话追踪数据发送到 Langfuse，用于监控、调试与成本分析。"
                />
                <div className={styles.toggleBlock}>
                  <div className={styles.toggleLine}>
                    <span>启用 Langfuse 追踪</span>
                    <Switch
                      label="启用 Langfuse 追踪"
                      testId="app-observability-enabled"
                      checked={obsEnabled}
                      disabled={!canWrite}
                      onChange={setObsEnabled}
                    />
                  </div>
                </div>
                {obsEnabled ? (
                  <>
                    <div className={styles.infoBanner}>
                      <span className={styles.infoBannerIcon}>
                        <SvgIcon path={ICON_INFO} size={14} />
                      </span>
                      <span>
                        保存后，每次对话轮次（控制台聊天与 IM 渠道）都会按 Langfuse 配置导出输入、输出与
                        Token 用量；当前版本提供配置持久化与连接测试，完整 trace 导出适配器后续接入。
                      </span>
                    </div>
                    <div className={styles.stack}>
                      <label className={styles.field}>
                        <span>Langfuse 地址 <em className={styles.required}>*</em></span>
                        <input
                          data-testid="app-langfuse-url"
                          value={obsBaseUrl}
                          placeholder="https://cloud.langfuse.com"
                          onChange={(event) => setObsBaseUrl(event.target.value)}
                        />
                      </label>
                      <label className={styles.field}>
                        <span>Public Key <em className={styles.required}>*</em></span>
                        <input
                          data-testid="app-langfuse-public"
                          value={obsPublicKey}
                          placeholder="pk-lf-…"
                          onChange={(event) => setObsPublicKey(event.target.value)}
                        />
                      </label>
                      <label className={styles.field}>
                        <span>Secret Key <em className={styles.required}>*</em></span>
                        <div className={styles.secretInput}>
                          <input
                            data-testid="app-langfuse-secret"
                            type={obsShowKey ? "text" : "password"}
                            value={obsSecretKey}
                            placeholder="sk-lf-…"
                            onChange={(event) => setObsSecretKey(event.target.value)}
                          />
                          <button
                            type="button"
                            className={styles.secretToggle}
                            aria-label={obsShowKey ? "隐藏 Secret Key" : "显示 Secret Key"}
                            onClick={() => void toggleObsSecret()}
                          >
                            <SvgIcon path={obsShowKey ? ICON_EYE_OFF : ICON_EYE} size={15} />
                          </button>
                        </div>
                      </label>
                    </div>
                  </>
                ) : null}
                <div className={styles.actionRow}>
                  <Button
                    size="sm"
                    data-testid="app-observability-save"
                    disabled={!canWrite}
                    loading={saveObservability.isPending}
                    onClick={saveObs}
                  >
                    保存
                  </Button>
                  <Button
                    size="sm"
                    variant="outline"
                    data-testid="app-observability-test"
                    disabled={!canWrite || !obsBaseUrl.trim()}
                    loading={testObservability.isPending}
                    onClick={testObs}
                  >
                    测试连接
                  </Button>
                  <Button
                    size="sm"
                    variant="outline"
                    onClick={() => {
                      void query.refetch();
                      setObsTestResult(null);
                    }}
                  >
                    <SvgIcon path={ICON_REFRESH} size={13} />
                    刷新
                  </Button>
                  {obsTestResult ? (
                    <span className={styles.muted}>{obsTestResult}</span>
                  ) : null}
                </div>
              </>
            ) : null}

            {sub === "https" ? (
              <>
                <TabIntro
                  icon={ICONS.https}
                  title="HTTPS (Let's Encrypt)"
                  subtitle="当服务监听 0.0.0.0:80 且域名已指向公网时，可申请免费 TLS 证书。签发后 HTTPS 走 443，HTTP 80 保留用于 ACME 续期。"
                />
                <div className={styles.infoBanner}>
                  <span className={styles.infoBannerIcon}>
                    <SvgIcon path={ICON_INFO} size={14} />
                  </span>
                  <span>
                    首次申请前请在反向代理中配置域名与 TLS 终结；当前版本不内置 ACME 证书申请服务，
                    可用 Nginx / Caddy / 云负载均衡申请证书，并将 PUBLIC_BASE_URL 设置为 HTTPS 地址。
                  </span>
                </div>
                <div className={styles.steps}>
                  {httpsSteps.map((step, index) => (
                    <span
                      key={step.id}
                      className={`${styles.step} ${
                        step.status === "ok"
                          ? styles.stepOk
                          : step.status === "warn"
                            ? styles.stepWarn
                            : ""
                      }`}
                      title={step.detail}
                    >
                      <span className={styles.stepNum}>{index + 1}</span>
                      {step.label}
                    </span>
                  ))}
                </div>
                <div className={styles.stack}>
                  <label className={styles.field}>
                    <span>域名</span>
                    <input
                      data-testid="app-https-domain"
                      value={domain}
                      placeholder="example.com"
                      onChange={(event) => setDomain(event.target.value)}
                    />
                  </label>
                  <div className={styles.toggleBlock}>
                    <div className={styles.toggleLine}>
                      <span>使用 Let's Encrypt 测试环境</span>
                      <Switch
                        label="使用 Let's Encrypt 测试环境"
                        testId="app-https-staging"
                        checked={staging}
                        disabled={!canWrite}
                        onChange={setStaging}
                      />
                    </div>
                    <p>测试环境证书不受浏览器信任，仅用于测试；当前仅记录检查参数。</p>
                  </div>
                  <div className={styles.actionRow}>
                    <Button
                      size="sm"
                      variant="outline"
                      data-testid="app-https-check"
                      loading={checkHttps.isPending}
                      onClick={runHttpsCheck}
                    >
                      运行检查
                    </Button>
                    <Button
                      size="sm"
                      disabled
                      title="内置 ACME 证书申请尚未接入，请使用反向代理"
                    >
                      申请证书
                    </Button>
                    <Button
                      size="sm"
                      variant="outline"
                      onClick={() => {
                        setHttpsResult(null);
                        void query.refetch();
                      }}
                    >
                      <SvgIcon path={ICON_REFRESH} size={13} />
                      刷新
                    </Button>
                  </div>
                  {httpsResult ? (
                    <div className={httpsResult.ok ? styles.infoBanner : styles.warnBanner}>
                      <span className={styles.infoBannerIcon}>
                        <SvgIcon path={ICON_INFO} size={14} />
                      </span>
                      <span>
                        {httpsResult.message}
                        {httpsResult.steps.map((step) => (
                          <span key={step.id} style={{ display: "block" }}>
                            {step.label}：{step.detail}
                          </span>
                        ))}
                      </span>
                    </div>
                  ) : null}
                </div>
              </>
            ) : null}

            {sub === "captcha" ? (
              <>
                <TabIntro
                  icon={ICONS.captcha}
                  title="登录验证码"
                  subtitle="可选的密码登录服务端验证码。滑块仅在前端生效；强校验需提供商会向厂商校验。"
                />
                <div className={styles.stack}>
                  <label className={styles.field}>
                    <span>当前提供商</span>
                    <select
                      data-testid="app-captcha-provider"
                      value={captchaProvider}
                      onChange={(event) => setCaptchaProvider(event.target.value)}
                    >
                      {CAPTCHA_OPTIONS.map(([value, label]) => (
                        <option key={value} value={value}>{label}</option>
                      ))}
                    </select>
                  </label>
                  <p className={styles.hint}>
                    来源：实例应用设置。当前版本保存提供商配置；登录页验证码组件与厂商校验端点尚未接入，
                    启用前请确认你已准备好对应服务配置。
                  </p>
                  <div className={styles.actionRow}>
                    <Button
                      size="sm"
                      data-testid="app-captcha-save"
                      disabled={!canWrite}
                      loading={saveCaptcha.isPending}
                      onClick={saveCaptchaConfig}
                    >
                      保存
                    </Button>
                  </div>
                </div>
              </>
            ) : null}

            {sub === "passkeys" ? (
              <>
                <TabIntro
                  icon={ICONS.passkeys}
                  title="通行密钥 (WebAuthn)"
                  subtitle="通行密钥注册与登录的 Relying Party 设置。生产环境 HTTPS 域名需要配置；本机 localhost 可不配。"
                />
                <div className={styles.subCard}>
                  <div>
                    <b>登录页显示「使用通行密钥登录」</b>
                    <p>
                      默认关闭。开启后，登录页会显示通行密钥登录入口；关闭后已添加的通行密钥仍可用于密码登录后的二次验证。
                    </p>
                  </div>
                  <Switch
                    label="登录页显示使用通行密钥登录"
                    testId="app-passkey-enabled"
                    checked={passkeyEnabled}
                    disabled={!canWrite}
                    onChange={setPasskeyEnabled}
                  />
                </div>
                <div className={styles.stack}>
                  <div className={styles.sectionHead}>
                    <span className={styles.sectionHeadIcon}>
                      <SvgIcon path={ICONS.passkeys} size={15} />
                    </span>
                    <div>
                      <h3>允许使用的网址</h3>
                      <p>未配置时，仅自动允许 http(s)://localhost。不能使用 IP（含 127.0.0.1）作为 RP ID。</p>
                    </div>
                  </div>
                  <div className={styles.currentOrigin}>
                    <div>
                      <span>你现在打开的站点</span>
                      <code>{window.location.origin}</code>
                    </div>
                    <Button
                      size="sm"
                      variant="outline"
                      data-testid="app-passkey-fill-site"
                      onClick={fillCurrentSite}
                    >
                      填入当前站点
                    </Button>
                  </div>
                  <label className={styles.field}>
                    <span>RP ID（域名）</span>
                    <input
                      data-testid="app-passkey-rpid"
                      value={rpId}
                      placeholder="example.com"
                      onChange={(event) => setRpId(event.target.value)}
                    />
                    <p className={styles.hint}>一般为站点主机名（不含端口），例如 example.com，不能是 IP 地址。</p>
                  </label>
                  <label className={styles.field}>
                    <span>允许的 Origin</span>
                    <textarea
                      data-testid="app-passkey-origins"
                      rows={4}
                      value={originsText}
                      placeholder="https://example.com"
                      onChange={(event) => setOriginsText(event.target.value)}
                    />
                    <p className={styles.hint}>每行一个 Origin（协议 + 主机 + 可选端口），例如 https://example.com</p>
                  </label>
                  <div className={styles.warnBanner}>
                    <span className={styles.infoBannerIcon}>
                      <SvgIcon path={ICON_INFO} size={14} />
                    </span>
                    <span>
                      当前版本尚未接入实例级 WebAuthn 注册/登录服务端端点（个人 TOTP 二次验证仍可用）；
                      保存后会持久化 Relying Party 配置，供后续接入使用。
                    </span>
                  </div>
                  <div className={styles.actionRow}>
                    <Button
                      size="sm"
                      data-testid="app-passkey-save"
                      disabled={!canWrite}
                      loading={savePasskeys.isPending}
                      onClick={savePasskeyConfig}
                    >
                      保存
                    </Button>
                  </div>
                </div>
              </>
            ) : null}

            {sub === "appconfig" ? (
              <>
                <TabIntro
                  icon={ICONS.appconfig}
                  title="应用配置"
                  subtitle="左侧修改监听地址、数据库和功能开关，右侧同时编辑 config.json。保存前会检查右侧是否为合法 JSON；右侧有未保存修改时，以文件内容为准。保存只写入 config.json，重启后生效；敏感密钥不会显示在此页面。"
                />
                <div className={styles.configPathRow}>
                  <span className={styles.muted}>配置文件</span>
                  <code>{data.config.path}</code>
                  {data.config.exists ? null : (
                    <span className={`${styles.badge} ${styles.badge}`}>尚未创建</span>
                  )}
                </div>
                <div className={styles.infoBanner}>
                  <span className={styles.infoBannerIcon}>
                    <SvgIcon path={ICON_INFO} size={14} />
                  </span>
                  <span>
                    这里不能重启服务。请在服务器上执行 <code>uv run poly serve</code> 重启服务；
                    当前生效配置由 config.json 与部署配置共同决定，敏感值不会显示在此页面。
                  </span>
                </div>
                {cfg ? (
                  <>
                    <div className={styles.configLayout}>
                      <div className={styles.configLeft}>
                        <section className={styles.configSection}>
                          <div className={styles.configSectionHead}>
                            <b>服务</b>
                            <p>监听地址、日志、时区、上传限制和 CORS。</p>
                          </div>
                          <div className={styles.configGrid}>
                            <label className={styles.field}>
                              <span>监听地址</span>
                              <input
                                data-testid="app-config-bind-host"
                                value={cfg.bind_host}
                                disabled={!canWrite}
                                onChange={(event) => patchConfig({
                                  bind_host: event.target.value,
                                })}
                              />
                              <p className={styles.hint}>127.0.0.1 仅本机；0.0.0.0 允许局域网访问。</p>
                            </label>
                            <label className={styles.field}>
                              <span>端口</span>
                              <input
                                data-testid="app-config-port"
                                type="number"
                                min={1}
                                max={65535}
                                value={cfg.port}
                                disabled={!canWrite}
                                onChange={(event) => patchConfig({
                                  port: Number(event.target.value) || 0,
                                })}
                              />
                              <p className={styles.hint}>0 表示由系统分配空闲端口。</p>
                            </label>
                            <label className={styles.field}>
                              <span>日志级别</span>
                              <select
                                data-testid="app-config-log-level"
                                value={cfg.log_level}
                                disabled={!canWrite}
                                onChange={(event) => patchConfig({
                                  log_level: event.target.value,
                                })}
                              >
                                {["debug", "info", "warning", "error"].map((level) => (
                                  <option key={level} value={level}>{level}</option>
                                ))}
                              </select>
                            </label>
                            <label className={styles.field}>
                              <span>上传上限 (MiB)</span>
                              <input
                                data-testid="app-config-max-upload"
                                type="number"
                                min={1}
                                max={1024}
                                value={cfg.max_upload_mb}
                                disabled={!canWrite}
                                onChange={(event) => patchConfig({
                                  max_upload_mb: Number(event.target.value) || 0,
                                })}
                              />
                              <p className={styles.hint}>聊天附件、工作区上传和知识库文档的单次上传上限。</p>
                            </label>
                            <label className={styles.field}>
                              <span>默认时区</span>
                              <select
                                data-testid="app-config-timezone"
                                value={cfg.default_timezone}
                                disabled={!canWrite}
                                onChange={(event) => patchConfig({
                                  default_timezone: event.target.value,
                                })}
                              >
                                {[
                                  "Asia/Shanghai", "Asia/Tokyo", "Asia/Singapore",
                                  "Europe/London", "America/New_York", "UTC",
                                ].includes(cfg.default_timezone) ? null : (
                                  <option value={cfg.default_timezone}>
                                    {cfg.default_timezone}
                                  </option>
                                )}
                                {[
                                  "Asia/Shanghai", "Asia/Tokyo", "Asia/Singapore",
                                  "Europe/London", "America/New_York", "UTC",
                                ].map((zone) => (
                                  <option key={zone} value={zone}>{zone}</option>
                                ))}
                              </select>
                              <p className={styles.hint}>IANA 时区，用于界面时间、定时任务和智能体。</p>
                            </label>
                          </div>
                          <label className={styles.field}>
                            <span>CORS 来源</span>
                            <textarea
                              data-testid="app-config-cors"
                              rows={3}
                              value={cfg.cors_origins.join("\n")}
                              disabled={!canWrite}
                              onChange={(event) => patchConfig({
                                cors_origins: event.target.value
                                  .split(/\r?\n/)
                                  .map((line) => line.trim())
                                  .filter(Boolean),
                              })}
                            />
                            <p className={styles.hint}>每行一个来源，例如 https://example.com。留空表示不额外放行。</p>
                          </label>
                        </section>

                        <section className={styles.configSection}>
                          <div className={styles.configSectionHead}>
                            <b>访问与特性</b>
                            <p>登录策略，以及是否提供控制台和 API 文档。</p>
                          </div>
                          <div className={styles.configGrid}>
                            <label className={styles.field}>
                              <span>访问令牌有效期（秒）</span>
                              <input
                                data-testid="app-config-access-ttl"
                                type="number"
                                min={1}
                                value={cfg.access_token_ttl_seconds}
                                disabled={!canWrite}
                                onChange={(event) => patchConfig({
                                  access_token_ttl_seconds: Number(event.target.value) || 0,
                                })}
                              />
                              <p className={styles.hint}>默认 86400（1 天）。</p>
                            </label>
                            <label className={styles.field}>
                              <span>登录失败次数上限</span>
                              <input
                                data-testid="app-config-login-attempts"
                                type="number"
                                min={1}
                                max={100}
                                value={cfg.login_max_attempts}
                                disabled={!canWrite}
                                onChange={(event) => patchConfig({
                                  login_max_attempts: Number(event.target.value) || 0,
                                })}
                              />
                            </label>
                            <label className={styles.field}>
                              <span>锁定时间（秒）</span>
                              <input
                                data-testid="app-config-lockout"
                                type="number"
                                min={1}
                                value={cfg.login_lockout_seconds}
                                disabled={!canWrite}
                                onChange={(event) => patchConfig({
                                  login_lockout_seconds: Number(event.target.value) || 0,
                                })}
                              />
                            </label>
                            <label className={styles.field}>
                              <span>会话有效期（秒）</span>
                              <input
                                data-testid="app-config-session-ttl"
                                type="number"
                                min={1}
                                value={cfg.session_ttl_seconds}
                                disabled={!canWrite}
                                onChange={(event) => patchConfig({
                                  session_ttl_seconds: Number(event.target.value) || 0,
                                })}
                              />
                              <p className={styles.hint}>刷新令牌与会话的默认有效期。</p>
                            </label>
                          </div>
                          <div className={styles.configToggleList}>
                            <div className={styles.configToggleRow}>
                              <div>
                                <b>启用控制台</b>
                                <p>在 / 提供已构建的控制台页面。</p>
                              </div>
                              <Switch
                                label="启用控制台"
                                testId="app-config-enable-dashboard"
                                checked={cfg.enable_dashboard}
                                disabled={!canWrite}
                                onChange={(next) => patchConfig({ enable_dashboard: next })}
                              />
                            </div>
                            <div className={styles.configToggleRow}>
                              <div>
                                <b>启用 API 文档</b>
                                <p>在 /docs 打开 Swagger 文档。</p>
                              </div>
                              <Switch
                                label="启用 API 文档"
                                testId="app-config-enable-api-docs"
                                checked={cfg.enable_api_docs}
                                disabled={!canWrite}
                                onChange={(next) => patchConfig({ enable_api_docs: next })}
                              />
                            </div>
                            <div className={styles.configToggleRow}>
                              <div>
                                <b>首次安装需要密码</b>
                                <p>关闭后可用环境变量做无人值守初始化。</p>
                              </div>
                              <Switch
                                label="首次安装需要密码"
                                testId="app-config-require-setup-password"
                                checked={cfg.require_setup_password}
                                disabled={!canWrite}
                                onChange={(next) => patchConfig({
                                  require_setup_password: next,
                                })}
                              />
                            </div>
                          </div>
                        </section>

                        <section className={styles.configSection}>
                          <div className={styles.configSectionHead}>
                            <b>数据库</b>
                            <p>控制面数据库。修改连接后必须重启，且不会自动迁移已有数据。</p>
                          </div>
                          <div className={styles.configGrid}>
                            <label className={styles.field}>
                              <span>数据库类型</span>
                              <select value={cfg.database.driver} disabled>
                                <option value="sqlite">SQLite</option>
                              </select>
                            </label>
                            <label className={styles.field}>
                              <span>SQLite 文件</span>
                              <input
                                data-testid="app-config-sqlite-path"
                                value={cfg.database.sqlite_path}
                                disabled={!canWrite}
                                onChange={(event) => patchDatabase({
                                  sqlite_path: event.target.value,
                                })}
                              />
                              <p className={styles.hint}>
                                相对路径基于服务工作目录；当前生效路径：{data.config.deployment.databasePath}
                              </p>
                            </label>
                          </div>
                        </section>

                        <section className={styles.configSection}>
                          <div className={styles.configSectionHead}>
                            <b>TLS</b>
                            <p>证书文件与 HTTPS 开关。签发证书也可以在「应用设置 → HTTPS」中完成。</p>
                          </div>
                          <div className={styles.configToggleList}>
                            <div className={styles.configToggleRow}>
                              <div>
                                <b>启用 TLS</b>
                                <p>使用下方证书文件对外提供 HTTPS。</p>
                              </div>
                              <Switch
                                label="启用 TLS"
                                testId="app-config-tls-enabled"
                                checked={cfg.tls.enabled}
                                disabled={!canWrite}
                                onChange={(next) => patchTls({ enabled: next })}
                              />
                            </div>
                            <div className={styles.configToggleRow}>
                              <div>
                                <b>ACME 测试环境</b>
                                <p>向 Let's Encrypt 测试目录申请证书。</p>
                              </div>
                              <Switch
                                label="ACME 测试环境"
                                testId="app-config-tls-staging"
                                checked={cfg.tls.acme_staging}
                                disabled={!canWrite}
                                onChange={(next) => patchTls({ acme_staging: next })}
                              />
                            </div>
                          </div>
                          <div className={styles.configGrid}>
                            <label className={styles.field}>
                              <span>模式</span>
                              <input
                                value={cfg.tls.mode}
                                disabled={!canWrite}
                                placeholder="例如 files"
                                onChange={(event) => patchTls({ mode: event.target.value })}
                              />
                            </label>
                            <label className={styles.field}>
                              <span>HTTP 端口</span>
                              <input
                                type="number"
                                min={1}
                                max={65535}
                                value={cfg.tls.http_port}
                                disabled={!canWrite}
                                onChange={(event) => patchTls({
                                  http_port: Number(event.target.value) || 0,
                                })}
                              />
                            </label>
                            <label className={styles.field}>
                              <span>证书文件</span>
                              <input
                                value={cfg.tls.cert_file}
                                disabled={!canWrite}
                                onChange={(event) => patchTls({
                                  cert_file: event.target.value,
                                })}
                              />
                            </label>
                            <label className={styles.field}>
                              <span>私钥文件</span>
                              <input
                                value={cfg.tls.key_file}
                                disabled={!canWrite}
                                onChange={(event) => patchTls({
                                  key_file: event.target.value,
                                })}
                              />
                            </label>
                            <label className={styles.field}>
                              <span>签发时间</span>
                              <input
                                value={cfg.tls.issued_at}
                                disabled={!canWrite}
                                onChange={(event) => patchTls({
                                  issued_at: event.target.value,
                                })}
                              />
                            </label>
                            <label className={styles.field}>
                              <span>到期时间</span>
                              <input
                                value={cfg.tls.expires_at}
                                disabled={!canWrite}
                                onChange={(event) => patchTls({
                                  expires_at: event.target.value,
                                })}
                              />
                            </label>
                          </div>
                          <label className={styles.field}>
                            <span>域名</span>
                            <textarea
                              rows={3}
                              value={cfg.tls.domains.join("\n")}
                              disabled={!canWrite}
                              onChange={(event) => patchTls({
                                domains: event.target.value
                                  .split(/\r?\n/)
                                  .map((line) => line.trim())
                                  .filter(Boolean),
                              })}
                            />
                            <p className={styles.hint}>每行一个域名。使用证书文件启用 TLS 后，执行 poly serve 时会传入证书与私钥。</p>
                          </label>
                        </section>
                      </div>

                      <div className={styles.configRight}>
                        <div className={styles.configRightHead}>
                          配置文件
                          <span />
                          <Button
                            size="sm"
                            variant="ghost"
                            onClick={() => void copyConfigJson()}
                          >
                            复制
                          </Button>
                        </div>
                        <div className={styles.configHintBar}>
                          保存前必须是 JSON 对象。右侧有修改时，保存以这里的内容为准，并格式化为缩进 JSON。
                          环境变量中的密钥不会显示在左侧表单中。
                        </div>
                        <div className={styles.editorWrap}>
                          <pre
                            ref={configLinesRef}
                            className={styles.configLines}
                            aria-hidden="true"
                          >
                            {configLineNumbers}
                          </pre>
                          <textarea
                            className={styles.configEditor}
                            data-testid="app-config-editor"
                            spellCheck={false}
                            value={configText}
                            onChange={(event) => editConfigText(event.target.value)}
                            onScroll={(event) => {
                              if (configLinesRef.current) {
                                configLinesRef.current.scrollTop = event.currentTarget.scrollTop;
                              }
                            }}
                          />
                        </div>
                        {configError ? (
                          <div className={styles.warnBanner}>{configError}</div>
                        ) : null}
                      </div>
                    </div>
                    <div className={styles.configSaveBar}>
                      <Button
                        size="sm"
                        data-testid="app-config-save"
                        disabled={!canWrite || !configDirty || Boolean(configError)}
                        loading={saveAppConfig.isPending}
                        onClick={saveConfig}
                      >
                        保存
                      </Button>
                      <span className={styles.muted}>
                        修改写入文件后，需要重启服务才会生效。
                      </span>
                      {configDirty ? (
                        <span className={`${styles.badge} ${styles.badgeAmber}`}>
                          有未保存修改
                        </span>
                      ) : null}
                    </div>
                  </>
                ) : null}
              </>
            ) : null}

            {sub === "updates" ? (
              <>
                <TabIntro
                  icon={ICONS.updates}
                  title="版本与更新"
                  subtitle="检查当前版本；右侧可按安装方式查看升级说明。"
                />
                <div className={styles.updateLayout}>
                  <div className={styles.updateCard}>
                    <div className={styles.updateCardHead}>
                      <span className={styles.sectionHeadIcon}>
                        <SvgIcon path={ICON_SPARK} size={16} />
                      </span>
                      <div>
                        <h3>版本升级</h3>
                        <p>检查是否有新版本；当前版本通过更新代码或重新安装后重启升级。</p>
                      </div>
                    </div>
                    <div className={styles.toggleBlock}>
                      <div className={styles.toggleLine}>
                        <span>只更新稳定版</span>
                        <Switch
                          label="只更新稳定版"
                          testId="app-update-stable-only"
                          checked={stableOnly}
                          onChange={setStableOnly}
                        />
                      </div>
                      <p>自动检查不会提醒测试版（alpha / beta / rc / dev），仍可手动检查并升级到测试版。</p>
                    </div>
                    <div className={styles.versionGrid}>
                      <div className={styles.versionBox}>
                        <span>当前版本</span>
                        <b>{data.update.currentVersion}</b>
                      </div>
                      <div className={styles.versionBox}>
                        <span>最新版本</span>
                        <b>{data.update.latestVersion}</b>
                      </div>
                    </div>
                    <div className={styles.warnBanner}>
                      <span className={styles.infoBannerIcon}>
                        <SvgIcon path={ICON_INFO} size={14} />
                      </span>
                      <span>
                        {data.update.updateAvailable
                          ? `发现新版本 ${data.update.latestVersion}`
                          : data.update.note}
                      </span>
                    </div>
                    <div className={styles.actionRow}>
                      <Button
                        size="sm"
                        variant="outline"
                        data-testid="app-update-check"
                        loading={checkUpdate.isPending}
                        onClick={runUpdateCheck}
                      >
                        <SvgIcon path={ICON_REFRESH} size={13} />
                        检查更新
                      </Button>
                    </div>
                  </div>

                  <div className={styles.updateCard}>
                    <div className={styles.updateCardHead}>
                      <span className={styles.sectionHeadIcon}>
                        <SvgIcon path={ICON_INFO} size={16} />
                      </span>
                      <div>
                        <h3>按安装方式更新</h3>
                        <p>若不能使用一键升级，请按你的安装方式选择下方命令。升级后请重启服务。</p>
                      </div>
                    </div>
                    <div className={styles.infoBanner}>
                      <span className={styles.infoBannerIcon}>
                        <SvgIcon path={ICON_INFO} size={14} />
                      </span>
                      <span>
                        升级不会清空本机数据：用户账号、专家、对话、记忆、通道、模型配置等均保留在
                        data 目录中；升级前建议先创建一个备份。
                      </span>
                    </div>
                    <div>
                      <div className={styles.updateBlock}>
                        <b>源码安装</b>
                        <p>从 Git 源码 / editable 安装时，拉取最新代码并同步依赖后重启：</p>
                        <pre className={styles.codeBlock}>{`git pull
uv sync
uv run poly serve`}</pre>
                      </div>
                      <div className={styles.updateBlock}>
                        <b>pip 安装</b>
                        <p>若使用 pip 安装到当前 Python 环境，可升级包本身：</p>
                        <pre className={styles.codeBlock}>{`pip install -U polyopus
poly serve`}</pre>
                      </div>
                      <div className={styles.updateBlock}>
                        <b>控制台更新</b>
                        <p>
                          当前版本尚未接入在线一键升级；请按上方方式升级后重启服务，
                          并在「备份与恢复」中确认备份可用。
                        </p>
                      </div>
                    </div>
                  </div>
                </div>
              </>
            ) : null}
          </div>
        )}
      </section>

      <Dialog
        open={envDialog.open}
        onOpenChange={(open) => {
          if (!open) {
            setEnvDialog({ open: false, editing: null, name: "", value: "", secret: false });
          }
        }}
        title={envDialog.editing ? "编辑环境变量" : "添加环境变量"}
        description="变量保存在实例设置中；Secret 类型默认脱敏展示，可点击小眼睛查看。"
        footer={(
          <>
            <Button
              variant="secondary"
              onClick={() => setEnvDialog({
                open: false, editing: null, name: "", value: "", secret: false,
              })}
            >
              取消
            </Button>
            <Button
              data-testid="app-env-save"
              loading={createEnv.isPending || updateEnv.isPending}
              onClick={() => void saveEnvDialog()}
            >
              {envDialog.editing ? "保存" : "添加"}
            </Button>
          </>
        )}
      >
        <div className={styles.dialogForm}>
          <label className={styles.field}>
            <span>变量名 <em className={styles.required}>*</em></span>
            <input
              data-testid="app-env-name"
              value={envDialog.name}
              disabled={Boolean(envDialog.editing)}
              placeholder="例如 SEARCH_API_KEY"
              onChange={(event) => setEnvDialog({
                ...envDialog, name: event.target.value,
              })}
            />
          </label>
          <label className={styles.field}>
            <span>值</span>
            <textarea
              data-testid="app-env-value"
              rows={3}
              value={envDialog.value}
              placeholder={envDialog.editing && envDialog.secret
                ? "留空保持不变"
                : "变量值"}
              onChange={(event) => setEnvDialog({
                ...envDialog, value: event.target.value,
              })}
            />
          </label>
          <label className={styles.dialogCheck}>
            <input
              type="checkbox"
              data-testid="app-env-secret"
              checked={envDialog.secret}
              onChange={(event) => setEnvDialog({
                ...envDialog, secret: event.target.checked,
              })}
            />
            作为敏感值加密保存（列表默认掩码显示）
          </label>
        </div>
      </Dialog>

      <Dialog
        open={deletingEnv !== null}
        onOpenChange={(open) => { if (!open) setDeletingEnv(null); }}
        title="删除环境变量"
        description={deletingEnv ? `确定删除 ${deletingEnv}？` : undefined}
        footer={(
          <>
            <Button variant="secondary" onClick={() => setDeletingEnv(null)}>取消</Button>
            <Button
              variant="danger"
              data-testid="app-env-delete-confirm"
              loading={deleteEnv.isPending}
              onClick={() => void confirmDeleteEnv()}
            >
              删除
            </Button>
          </>
        )}
      >
        <p className={styles.hint}>删除后新启动的插件 / MCP 运行时将不再继承该变量。</p>
      </Dialog>
    </div>
  );
}
