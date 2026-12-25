/** Admin → 应用设置: env vars, observability, backup, HTTPS, captcha,
 * passkeys, read-only runtime config and update instructions. */

import { useEffect, useRef, useState } from "react";
import { useSearchParams } from "react-router";
import { Button, Dialog, ErrorState, Loading, Tabs } from "@/components/ui";
import { useCan } from "@/lib/auth/permissions";
import { useAdminOpsT } from "@/lib/adminOpsI18n";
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

import {
  AdminAppCaptchaSection, AdminAppEnvSection, AdminAppHttpsSection,
  AdminAppObservabilitySection, AdminAppPasskeysSection,
} from "./AdminAppConnectionSections";
import { AdminAppConfigSection } from "./AdminAppConfigSection";
import { AdminAppUpdatesSection } from "./AdminAppUpdatesSection";
import { appTabVisible } from "./adminTabs";
import {
  CAPTCHA_OPTIONS, DEFAULT_HTTPS_STEPS, ICONS, SUB_TABS, SvgIcon, messageOf,
} from "./AdminAppShared";
import type { SubTab } from "./AdminAppShared";

export function AdminAppTab({
  onNotice, onError,
}: {
  onNotice: (message: string) => void;
  onError: (message: string) => void;
}) {
  const ct = useAdminOpsT();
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
  const availableTabs = SUB_TABS.filter(([key]) => appTabVisible(key, query.data));
  const sub: SubTab = availableTabs.some(([key]) => key === subParam)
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
      onError(ct("请填写变量名"));
      return;
    }
    try {
      if (envDialog.editing) {
        await updateEnv.mutateAsync({
          name: envDialog.editing,
          ...(value !== "" || !envDialog.secret ? { value } : {}),
          secret: envDialog.secret,
        });
        onNotice(ct("已更新环境变量 {name}", { name }));
      } else {
        await createEnv.mutateAsync({ name, value, secret: envDialog.secret });
        onNotice(ct("已添加环境变量 {name}", { name }));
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
      onNotice(ct("已删除环境变量 {name}", { name: deletingEnv }));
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
          onNotice(ct("已保存可观测设置（仅保存配置，不导出 trace）"));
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
            ct("{status}：{message} · {latencyMs}ms", {
              status: result.ok ? ct("连接成功") : ct("连接失败"),
              message: result.message,
              latencyMs: result.latencyMs,
            }),
          );
          if (result.ok) {
            onNotice(ct("Langfuse 连接成功 · {latencyMs}ms", {
              latencyMs: result.latencyMs,
            }));
          } else {
            onError(ct("Langfuse 连接失败：{message}", { message: result.message }));
          }
        },
        onError: (error) => onError(messageOf(error)),
      },
    );
  }

  function saveCaptchaConfig() {
    const providerLabel = CAPTCHA_OPTIONS.find(([key]) => key === captchaProvider)?.[1]
      ?? captchaProvider;
    saveCaptcha.mutate(captchaProvider, {
      onSuccess: () => onNotice(ct("已保存登录验证码配置（仅保存，当前不生效）：{provider}", {
        provider: ct(providerLabel),
      })),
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
        onSuccess: () => onNotice(ct("已保存通行密钥设置（仅保存，当前不生效）")),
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
          onNotice(
            result.ok
              ? ct("HTTPS 检查完成（仅本地配置，不申请证书）")
              : ct("HTTPS 检查完成，请查看结果"),
          );
        },
        onError: (error) => onError(messageOf(error)),
      },
    );
  }

  function runUpdateCheck() {
    checkUpdate.mutate(undefined, {
      onSuccess: (info) => onNotice(
        ct("当前版本 {currentVersion}；{note}", {
          currentVersion: info.currentVersion,
          note: info.note,
        }),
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
        throw new Error(ct("配置必须包含 database 与 tls 对象"));
      }
      setConfigDraft(parsed);
      setConfigError(null);
    } catch (error) {
      setConfigError(ct("JSON 无法解析：{error}", { error: messageOf(error) }));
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
        onNotice(ct("已保存应用配置，重启服务后生效"));
      },
      onError: (error) => onError(messageOf(error)),
    });
  }

  async function copyConfigJson() {
    try {
      await navigator.clipboard.writeText(configText);
      onNotice(ct("已复制配置 JSON"));
    } catch {
      onError(ct("复制失败，请手动选择文本"));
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
            ariaLabel={ct("应用设置")}
            value={sub}
            onChange={setSub}
            size="lg"
            items={availableTabs.map(([key, label]) => ({
              key,
              testId: `admin-subtab-${key}`,
              label: (
                <span className={styles.tabLabel}>
                  <SvgIcon path={ICONS[key]} size={14} />
                  {ct(label)}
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
          <div className={styles.content}><Loading label={ct("载入应用设置…")} /></div>
        ) : query.isError || !data ? (
          <div className={styles.content}>
            <ErrorState
              message={ct("应用设置加载失败")}
              onRetry={() => void query.refetch()}
            />
          </div>
        ) : (
          <div className={styles.content}>
            {sub === "env" ? (
              <AdminAppEnvSection
                envVars={data.envVars} canWrite={canWrite} revealedEnv={revealedEnv}
                toggleRevealEnv={toggleRevealEnv} setEnvDialog={setEnvDialog}
                setDeletingEnv={setDeletingEnv}
              />
            ) : null}

            {sub === "observability" ? (
              <AdminAppObservabilitySection
                obsEnabled={obsEnabled} setObsEnabled={setObsEnabled}
                canWrite={canWrite} obsBaseUrl={obsBaseUrl}
                setObsBaseUrl={setObsBaseUrl} obsPublicKey={obsPublicKey}
                setObsPublicKey={setObsPublicKey} obsSecretKey={obsSecretKey}
                setObsSecretKey={setObsSecretKey} obsShowKey={obsShowKey}
                toggleObsSecret={toggleObsSecret} saveObservability={saveObservability}
                saveObs={saveObs} testObservability={testObservability}
                testObs={testObs} query={query} setObsTestResult={setObsTestResult}
                obsTestResult={obsTestResult}
                observabilityEffective={Boolean(data.observability.effective)}
                observabilityNote={data.observability.note}
              />
            ) : null}

            {sub === "https" ? (
              <AdminAppHttpsSection
                httpsSteps={httpsSteps} domain={domain} setDomain={setDomain}
                staging={staging} setStaging={setStaging} canWrite={canWrite}
                checkHttps={checkHttps} runHttpsCheck={runHttpsCheck}
                httpsResult={httpsResult} setHttpsResult={setHttpsResult}
                query={query}
              />
            ) : null}

            {sub === "captcha" ? (
              <AdminAppCaptchaSection
                captchaProvider={captchaProvider}
                setCaptchaProvider={setCaptchaProvider} canWrite={canWrite}
                saveCaptcha={saveCaptcha} saveCaptchaConfig={saveCaptchaConfig}
                captchaEffective={Boolean(data.captcha.effective)}
                captchaNote={data.captcha.note}
              />
            ) : null}

            {sub === "passkeys" ? (
              <AdminAppPasskeysSection
                canWrite={canWrite} passkeyEnabled={passkeyEnabled}
                setPasskeyEnabled={setPasskeyEnabled} rpId={rpId}
                setRpId={setRpId} originsText={originsText}
                setOriginsText={setOriginsText} fillCurrentSite={fillCurrentSite}
                savePasskeys={savePasskeys} savePasskeyConfig={savePasskeyConfig}
                passkeysEffective={Boolean(data.passkeys.effective)}
                passkeysNote={data.passkeys.note}
              />
            ) : null}

            {sub === "appconfig" ? (
              <AdminAppConfigSection
                configPath={data.config.path} configExists={data.config.exists}
                configDatabasePath={data.config.deployment.databasePath}
                cfg={cfg} canWrite={canWrite} patchConfig={patchConfig}
                patchTls={patchTls} patchDatabase={patchDatabase}
                configText={configText} configLineNumbers={configLineNumbers}
                configError={configError} editConfigText={editConfigText}
                configLinesRef={configLinesRef} copyConfigJson={copyConfigJson}
                saveConfig={saveConfig} saveAppConfig={saveAppConfig}
                configDirty={configDirty}
              />
            ) : null}

            {sub === "updates" ? (
              <AdminAppUpdatesSection
                stableOnly={stableOnly} setStableOnly={setStableOnly}
                update={data.update} checkUpdate={checkUpdate}
                runUpdateCheck={runUpdateCheck}
              />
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
        title={envDialog.editing ? ct("编辑环境变量") : ct("添加环境变量")}
        description={ct("变量保存在实例设置中；Secret 类型默认脱敏展示，可点击小眼睛查看。")}
        footer={(
          <>
            <Button
              variant="secondary"
              onClick={() => setEnvDialog({
                open: false, editing: null, name: "", value: "", secret: false,
              })}
            >
              {ct("取消")}
            </Button>
            <Button
              data-testid="app-env-save"
              loading={createEnv.isPending || updateEnv.isPending}
              onClick={() => void saveEnvDialog()}
            >
              {envDialog.editing ? ct("保存") : ct("添加")}
            </Button>
          </>
        )}
      >
        <div className={styles.dialogForm}>
          <label className={styles.field}>
            <span>{ct("变量名")} <em className={styles.required}>*</em></span>
            <input
              data-testid="app-env-name"
              value={envDialog.name}
              disabled={Boolean(envDialog.editing)}
              placeholder={ct("例如 SEARCH_API_KEY")}
              onChange={(event) => setEnvDialog({
                ...envDialog, name: event.target.value,
              })}
            />
          </label>
          <label className={styles.field}>
            <span>{ct("值")}</span>
            <textarea
              data-testid="app-env-value"
              rows={3}
              value={envDialog.value}
              placeholder={envDialog.editing && envDialog.secret
                ? ct("留空保持不变")
                : ct("变量值")}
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
            {ct("作为敏感值加密保存（列表默认掩码显示）")}
          </label>
        </div>
      </Dialog>

      <Dialog
        open={deletingEnv !== null}
        onOpenChange={(open) => { if (!open) setDeletingEnv(null); }}
        title={ct("删除环境变量")}
        description={deletingEnv ? ct("确定删除 {name}？", { name: deletingEnv }) : undefined}
        footer={(
          <>
            <Button variant="secondary" onClick={() => setDeletingEnv(null)}>{ct("取消")}</Button>
            <Button
              variant="danger"
              data-testid="app-env-delete-confirm"
              loading={deleteEnv.isPending}
              onClick={() => void confirmDeleteEnv()}
            >
              {ct("删除")}
            </Button>
          </>
        )}
      >
        <p className={styles.hint}>{ct("删除后新启动的插件运行时将不再继承该变量。")}</p>
      </Dialog>
    </div>
  );
}
