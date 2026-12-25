import { Button, Switch } from "@/components/ui";
import type { Dispatch, SetStateAction } from "react";
import type {
  useCheckHttps, useSaveCaptcha,
  useSaveObservability, useSavePasskeys, useTestObservability,
} from "@/features/admin/api";
import type { AppEnvVarRow, HttpsCheckResult } from "@/lib/api/wire";
import { useAdminOpsT } from "@/lib/adminOpsI18n";
import styles from "./AdminApp.module.css";
import {
  CAPTCHA_OPTIONS, ICON_EYE, ICON_EDIT, ICON_EYE_OFF, ICON_INFO,
  ICON_KEY, ICON_REFRESH, ICON_TRASH, ICONS, SvgIcon, TabIntro,
} from "./AdminAppShared";


export function AdminAppEnvSection({
  envVars, canWrite, revealedEnv, toggleRevealEnv, setEnvDialog,
  setDeletingEnv,
}: {
  envVars: AppEnvVarRow[];
  canWrite: boolean;
  revealedEnv: Record<string, string>;
  toggleRevealEnv: (name: string) => Promise<void>;
  setEnvDialog: (value: {
    open: boolean; editing: string | null; name: string;
    value: string; secret: boolean;
  }) => void;
  setDeletingEnv: (name: string | null) => void;
}) {
  const ct = useAdminOpsT();
  return (
    <>
                <TabIntro
                  icon={ICONS.env}
                  title={ct("环境变量")}
                  subtitle={(
                    <>
                      {ct("全局变量加密保存在实例设置中，仅已授权声明 env 权限的插件运行时启动时会继承这些变量； 不会注入 MCP 连接器，也不会写入智能体工作区")}
                      {" "}<code>.env</code>{ct("。")}
                    </>
                  )}
                />
                <div className={styles.envCard}>
                  <div className={styles.envHead}>
                    {ct("{n} 变量", { n: envVars.length })}
                  </div>
                  {envVars.length === 0 ? (
                    <div className={styles.envEmpty}>
                      <span className={styles.envEmptyIcon}>
                        <SvgIcon path={ICON_KEY} size={28} />
                      </span>
                      <span>{ct("尚未配置环境变量")}</span>
                    </div>
                  ) : (
                    <table className={styles.envTable}>
                      <thead>
                        <tr>
                          <th>{ct("变量名")}</th>
                          <th>{ct("值")}</th>
                          <th style={{ width: 150 }}>{ct("操作")}</th>
                        </tr>
                      </thead>
                      <tbody>
                        {envVars.map((item) => {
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
                                    {ct("加密")}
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
                                      aria-label={ct(revealed !== undefined
                                        ? "隐藏 {name}" : "查看 {name}", { name: item.name })}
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
                                    aria-label={ct("编辑 {name}", { name: item.name })}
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
                                    aria-label={ct("删除 {name}", { name: item.name })}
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
                      {ct("＋ 添加变量")}
                    </Button>
                  </div>
                </div>
    </>
  );
}

export function AdminAppObservabilitySection({
  obsEnabled, setObsEnabled, canWrite, obsBaseUrl, setObsBaseUrl,
  obsPublicKey, setObsPublicKey, obsSecretKey, setObsSecretKey, obsShowKey,
  toggleObsSecret, saveObservability, saveObs, testObservability, testObs,
  query, setObsTestResult, obsTestResult, observabilityEffective, observabilityNote,
}: {
  obsEnabled: boolean;
  setObsEnabled: (value: boolean) => void;
  canWrite: boolean;
  obsBaseUrl: string;
  setObsBaseUrl: (value: string) => void;
  obsPublicKey: string;
  setObsPublicKey: (value: string) => void;
  obsSecretKey: string;
  setObsSecretKey: (value: string) => void;
  obsShowKey: boolean;
  toggleObsSecret: () => Promise<void>;
  saveObservability: ReturnType<typeof useSaveObservability>;
  saveObs: () => void;
  testObservability: ReturnType<typeof useTestObservability>;
  testObs: () => void;
  query: { refetch: () => unknown };
  setObsTestResult: Dispatch<SetStateAction<string | null>>;
  obsTestResult: string | null;
  observabilityEffective: boolean;
  observabilityNote?: string;
}) {
  const ct = useAdminOpsT();
  return (
    <>
                <TabIntro
                  icon={ICONS.observability}
                  title={ct("Langfuse（仅保存配置，Trace 导出未接入）")}
                  subtitle={ct("当前可保存 Langfuse 连接配置并测试连通性；对话 trace 尚未实际上报。")}
                />
                <div className={styles.warnBanner} data-testid="app-observability-not-effective">
                  <span className={styles.infoBannerIcon}>
                    <SvgIcon path={ICON_INFO} size={14} />
                  </span>
                  <span>
                    {observabilityNote
                      ?? ct("仅保存配置与连接测试；当前不会实际导出对话 trace，启用后不生效。")}
                    {observabilityEffective ? "" : ct("（仅保存 · 未生效）")}
                  </span>
                </div>
                <div className={styles.toggleBlock}>
                  <div className={styles.toggleLine}>
                    <span>{ct("启用 Langfuse 追踪")}</span>
                    <Switch
                      label={ct("启用 Langfuse 追踪")}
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
                        {ct("保存后不会改变对话执行，也不会实际上报 trace；当前仅持久化连接配置， 「测试连接」会真实请求 Langfuse 健康检查端点。")}
                      </span>
                    </div>
                    <div className={styles.stack}>
                      <label className={styles.field}>
                        <span>{ct("Langfuse 地址")} <em className={styles.required}>*</em></span>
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
                            aria-label={obsShowKey ? ct("隐藏 Secret Key") : ct("显示 Secret Key")}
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
                    {ct("保存")}
                  </Button>
                  <Button
                    size="sm"
                    variant="outline"
                    data-testid="app-observability-test"
                    disabled={!canWrite || !obsBaseUrl.trim()}
                    loading={testObservability.isPending}
                    onClick={testObs}
                  >
                    {ct("测试连接")}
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
                    {ct("刷新")}
                  </Button>
                  {obsTestResult ? (
                    <span className={styles.muted}>{obsTestResult}</span>
                  ) : null}
                </div>
    </>
  );
}

export function AdminAppHttpsSection({
  httpsSteps, domain, setDomain, staging, setStaging, canWrite,
  checkHttps, runHttpsCheck, httpsResult, setHttpsResult, query,
}: {
  httpsSteps: HttpsCheckResult["steps"];
  domain: string;
  setDomain: Dispatch<SetStateAction<string>>;
  staging: boolean;
  setStaging: Dispatch<SetStateAction<boolean>>;
  canWrite: boolean;
  checkHttps: ReturnType<typeof useCheckHttps>;
  runHttpsCheck: () => void;
  httpsResult: HttpsCheckResult | null;
  setHttpsResult: Dispatch<SetStateAction<HttpsCheckResult | null>>;
  query: { refetch: () => unknown };
}) {
  const ct = useAdminOpsT();
  return (
    <>
                <TabIntro
                  icon={ICONS.https}
                  title={ct("HTTPS 配置检查（Let's Encrypt 未内置）")}
                  subtitle={ct("仅检查域名格式与 PUBLIC_BASE_URL 配置，不会申请或安装 TLS 证书；请由反向代理终结 TLS。")}
                />
                <div className={styles.infoBanner} data-testid="app-https-local-only">
                  <span className={styles.infoBannerIcon}>
                    <SvgIcon path={ICON_INFO} size={14} />
                  </span>
                  <span>
                    {ct("仅执行本地配置检查：不会 DNS 验证、不会申请证书、不会重启代理。 请在 Nginx / Caddy / 云负载均衡申请证书，并将 PUBLIC_BASE_URL 设置为 HTTPS 地址。")}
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
                      title={ct(step.detail)}
                    >
                      <span className={styles.stepNum}>{index + 1}</span>
                      {ct(step.label)}
                    </span>
                  ))}
                </div>
                <div className={styles.stack}>
                  <label className={styles.field}>
                    <span>{ct("域名")}</span>
                    <input
                      data-testid="app-https-domain"
                      value={domain}
                      placeholder="example.com"
                      onChange={(event) => setDomain(event.target.value)}
                    />
                  </label>
                  <div className={styles.toggleBlock}>
                    <div className={styles.toggleLine}>
                      <span>{ct("使用 Let's Encrypt 测试环境")}</span>
                      <Switch
                        label={ct("使用 Let's Encrypt 测试环境")}
                        testId="app-https-staging"
                        checked={staging}
                        disabled={!canWrite}
                        onChange={setStaging}
                      />
                    </div>
                    <p>{ct("测试环境证书不受浏览器信任，仅用于测试；当前仅记录检查参数。")}</p>
                  </div>
                  <div className={styles.actionRow}>
                    <Button
                      size="sm"
                      variant="outline"
                      data-testid="app-https-check"
                      loading={checkHttps.isPending}
                      onClick={runHttpsCheck}
                    >
                      {ct("运行检查")}
                    </Button>
                    <Button
                      size="sm"
                      disabled
                      title={ct("内置 ACME 证书申请尚未接入，请使用反向代理")}
                    >
                      {ct("申请证书（未接入）")}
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
                      {ct("刷新")}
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
                            {ct("{label}：{detail}", {
                              label: ct(step.label),
                              detail: ct(step.detail),
                            })}
                          </span>
                        ))}
                      </span>
                    </div>
                  ) : null}
                </div>
    </>
  );
}

export function AdminAppCaptchaSection({
  captchaProvider, setCaptchaProvider, canWrite, saveCaptcha, saveCaptchaConfig,
  captchaEffective, captchaNote,
}: {
  captchaProvider: string;
  setCaptchaProvider: Dispatch<SetStateAction<string>>;
  canWrite: boolean;
  saveCaptcha: ReturnType<typeof useSaveCaptcha>;
  saveCaptchaConfig: () => void;
  captchaEffective: boolean;
  captchaNote?: string;
}) {
  const ct = useAdminOpsT();
  const editable = canWrite && captchaEffective;
  return (
    <>
                <TabIntro
                  icon={ICONS.captcha}
                  title={ct("登录验证码（仅保存配置，当前不生效）")}
                  subtitle={ct("登录页验证码组件与厂商校验尚未接入；当前配置只保存，不会保护登录。")}
                />
                <div className={styles.warnBanner} data-testid="app-captcha-not-effective">
                  <span className={styles.infoBannerIcon}>
                    <SvgIcon path={ICON_INFO} size={14} />
                  </span>
                  <span>
                    {captchaNote
                      ?? ct("仅保存提供商配置；登录页验证码与厂商校验尚未接入，当前不会生效。")}
                  </span>
                </div>
                <div className={styles.stack}>
                  <label className={styles.field}>
                    <span>{ct("当前提供商")}</span>
                    <select
                      data-testid="app-captcha-provider"
                      value={captchaProvider}
                      disabled={!editable}
                      title={editable ? undefined : ct("登录验证码尚未接入，配置不会生效")}
                      onChange={(event) => setCaptchaProvider(event.target.value)}
                    >
                      {CAPTCHA_OPTIONS.map(([value, label]) => (
                        <option key={value} value={value}>{ct(label)}</option>
                      ))}
                    </select>
                  </label>
                  <p className={styles.hint}>
                    {ct("来源：实例应用设置。当前版本未接入登录页验证码组件与厂商校验端点， 控件已置灰，保存的提供商配置不会生效。")}
                  </p>
                  <div className={styles.actionRow}>
                    <Button
                      size="sm"
                      data-testid="app-captcha-save"
                      disabled={!editable}
                      loading={saveCaptcha.isPending}
                      onClick={saveCaptchaConfig}
                    >
                      {ct("保存（未接入）")}
                    </Button>
                  </div>
                </div>
    </>
  );
}

export function AdminAppPasskeysSection({
  canWrite, passkeyEnabled, setPasskeyEnabled, rpId, setRpId, originsText,
  setOriginsText, fillCurrentSite, savePasskeys, savePasskeyConfig,
  passkeysEffective, passkeysNote,
}: {
  canWrite: boolean;
  passkeyEnabled: boolean;
  setPasskeyEnabled: Dispatch<SetStateAction<boolean>>;
  rpId: string;
  setRpId: Dispatch<SetStateAction<string>>;
  originsText: string;
  setOriginsText: Dispatch<SetStateAction<string>>;
  fillCurrentSite: () => void;
  savePasskeys: ReturnType<typeof useSavePasskeys>;
  savePasskeyConfig: () => void;
  passkeysEffective: boolean;
  passkeysNote?: string;
}) {
  const ct = useAdminOpsT();
  const editable = canWrite && passkeysEffective;
  return (
    <>
                <TabIntro
                  icon={ICONS.passkeys}
                  title={ct("通行密钥 (WebAuthn，仅保存配置)")}
                  subtitle={ct("实例级 WebAuthn 注册/登录尚未接入；当前配置只保存，不会在登录页生效。")}
                />
                <div className={styles.subCard}>
                  <div>
                    <b>{ct("登录页显示「使用通行密钥登录」")}</b>
                    <p>
                      {ct("默认关闭。开启后，登录页会显示通行密钥登录入口；关闭后已添加的通行密钥仍可用于密码登录后的二次验证。")}
                    </p>
                  </div>
                  <Switch
                    label={ct("登录页显示使用通行密钥登录")}
                    testId="app-passkey-enabled"
                    checked={passkeyEnabled}
                    disabled={!editable}
                    onChange={setPasskeyEnabled}
                  />
                </div>
                <div className={styles.stack}>
                  <div className={styles.sectionHead}>
                    <span className={styles.sectionHeadIcon}>
                      <SvgIcon path={ICONS.passkeys} size={15} />
                    </span>
                    <div>
                      <h3>{ct("允许使用的网址")}</h3>
                      <p>{ct("未配置时，仅自动允许 http(s)://localhost。不能使用 IP（含 127.0.0.1）作为 RP ID。")}</p>
                    </div>
                  </div>
                  <div className={styles.currentOrigin}>
                    <div>
                      <span>{ct("你现在打开的站点")}</span>
                      <code>{window.location.origin}</code>
                    </div>
                    <Button
                      size="sm"
                      variant="outline"
                      data-testid="app-passkey-fill-site"
                      disabled={!editable}
                      onClick={fillCurrentSite}
                    >
                      {ct("填入当前站点")}
                    </Button>
                  </div>
                  <label className={styles.field}>
                    <span>{ct("RP ID（域名）")}</span>
                    <input
                      data-testid="app-passkey-rpid"
                      value={rpId}
                      placeholder="example.com"
                      disabled={!editable}
                      onChange={(event) => setRpId(event.target.value)}
                    />
                    <p className={styles.hint}>{ct("一般为站点主机名（不含端口），例如 example.com，不能是 IP 地址。")}</p>
                  </label>
                  <label className={styles.field}>
                    <span>{ct("允许的 Origin")}</span>
                    <textarea
                      data-testid="app-passkey-origins"
                      rows={4}
                      value={originsText}
                      placeholder="https://example.com"
                      disabled={!editable}
                      onChange={(event) => setOriginsText(event.target.value)}
                    />
                    <p className={styles.hint}>{ct("每行一个 Origin（协议 + 主机 + 可选端口），例如 https://example.com")}</p>
                  </label>
                  <div className={styles.warnBanner} data-testid="app-passkey-not-effective">
                    <span className={styles.infoBannerIcon}>
                      <SvgIcon path={ICON_INFO} size={14} />
                    </span>
                    <span>
                      {passkeysNote
                        ?? ct("仅保存 WebAuthn Relying Party 配置；实例级通行密钥注册/登录尚未接入，当前不会生效。")}
                      {ct("个人 TOTP 二次验证仍可用。")}
                    </span>
                  </div>
                  <div className={styles.actionRow}>
                    <Button
                      size="sm"
                      data-testid="app-passkey-save"
                      disabled={!editable}
                      loading={savePasskeys.isPending}
                      onClick={savePasskeyConfig}
                    >
                      {ct("保存（未接入）")}
                    </Button>
                  </div>
                </div>
    </>
  );
}
