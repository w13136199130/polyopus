import { Button, Switch } from "@/components/ui";
import type { RefObject } from "react";
import type { useSaveAppConfig } from "@/features/admin/api";
import type { AppConfigFile } from "@/lib/api/wire";
import { useAdminOpsT } from "@/lib/adminOpsI18n";
import styles from "./AdminApp.module.css";
import {
  ICON_INFO, ICONS, SvgIcon, TabIntro,
} from "./AdminAppShared";

export function AdminAppConfigSection({
  configPath, configExists, configDatabasePath, cfg, canWrite, patchConfig, patchTls, patchDatabase,
  configText, configLineNumbers, configError, editConfigText, configLinesRef,
  copyConfigJson, saveConfig, saveAppConfig, configDirty,
}: {
  configPath: string;
  configExists: boolean;
  configDatabasePath: string;
  cfg: AppConfigFile | null;
  canWrite: boolean;
  patchConfig: (patch: Partial<AppConfigFile>) => void;
  patchTls: (patch: Partial<AppConfigFile["tls"]>) => void;
  patchDatabase: (patch: Partial<AppConfigFile["database"]>) => void;
  configText: string;
  configLineNumbers: string;
  configError: string | null;
  editConfigText: (value: string) => void;
  configLinesRef: RefObject<HTMLPreElement | null>;
  copyConfigJson: () => Promise<void>;
  saveConfig: () => void;
  saveAppConfig: ReturnType<typeof useSaveAppConfig>;
  configDirty: boolean;
}) {
  const ct = useAdminOpsT();
  return (
    <>
                <TabIntro
                  icon={ICONS.appconfig}
                  title={ct("应用配置")}
                  subtitle={ct("左侧修改监听地址、数据库和功能开关，右侧同时编辑 config.json。保存前会检查右侧是否为合法 JSON；右侧有未保存修改时，以文件内容为准。保存只写入 config.json，重启后生效；敏感密钥不会显示在此页面。")}
                />
                <div className={styles.configPathRow}>
                  <span className={styles.muted}>{ct("配置文件")}</span>
                  <code>{configPath}</code>
                  {configExists ? null : (
                    <span className={`${styles.badge} ${styles.badge}`}>{ct("尚未创建")}</span>
                  )}
                </div>
                <div className={styles.infoBanner}>
                  <span className={styles.infoBannerIcon}>
                    <SvgIcon path={ICON_INFO} size={14} />
                  </span>
                  <span>
                    {ct("这里不能重启服务。请在服务器上执行 ")}
                    <code>uv run poly serve</code>
                    {ct(" 重启服务； 当前生效配置由 config.json 与部署配置共同决定，敏感值不会显示在此页面。")}
                  </span>
                </div>
                {cfg ? (
                  <>
                    <div className={styles.configLayout}>
                      <div className={styles.configLeft}>
                        <section className={styles.configSection}>
                          <div className={styles.configSectionHead}>
                            <b>{ct("服务")}</b>
                            <p>{ct("监听地址、日志、时区、上传限制和 CORS。")}</p>
                          </div>
                          <div className={styles.configGrid}>
                            <label className={styles.field}>
                              <span>{ct("监听地址")}</span>
                              <input
                                data-testid="app-config-bind-host"
                                value={cfg.bind_host}
                                disabled={!canWrite}
                                onChange={(event) => patchConfig({
                                  bind_host: event.target.value,
                                })}
                              />
                              <p className={styles.hint}>{ct("127.0.0.1 仅本机；0.0.0.0 允许局域网访问。")}</p>
                            </label>
                            <label className={styles.field}>
                              <span>{ct("端口")}</span>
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
                              <p className={styles.hint}>{ct("0 表示由系统分配空闲端口。")}</p>
                            </label>
                            <label className={styles.field}>
                              <span>{ct("日志级别")}</span>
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
                              <span>{ct("上传上限 (MiB)")}</span>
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
                              <p className={styles.hint}>{ct("聊天附件、工作区上传和知识库文档的单次上传上限。")}</p>
                            </label>
                          </div>
                          <label className={styles.field}>
                            <span>{ct("CORS 来源")}</span>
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
                            <p className={styles.hint}>{ct("每行一个来源，例如 https://example.com。留空表示不额外放行。")}</p>
                          </label>
                        </section>

                        <section className={styles.configSection}>
                          <div className={styles.configSectionHead}>
                            <b>{ct("访问与特性")}</b>
                            <p>{ct("登录策略，以及是否提供控制台和 API 文档。")}</p>
                          </div>
                          <div className={styles.configGrid}>
                            <label className={styles.field}>
                              <span>{ct("访问令牌有效期（秒）")}</span>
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
                              <p className={styles.hint}>{ct("默认 86400（1 天）。")}</p>
                            </label>
                            <label className={styles.field}>
                              <span>{ct("登录失败次数上限")}</span>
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
                              <span>{ct("锁定时间（秒）")}</span>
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
                              <span>{ct("会话有效期（秒）")}</span>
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
                              <p className={styles.hint}>{ct("刷新令牌与会话的默认有效期。")}</p>
                            </label>
                          </div>
                          <div className={styles.configToggleList}>
                            <div className={styles.configToggleRow}>
                              <div>
                                <b>{ct("启用控制台")}</b>
                                <p>{ct("在 / 提供已构建的控制台页面。")}</p>
                              </div>
                              <Switch
                                label={ct("启用控制台")}
                                testId="app-config-enable-dashboard"
                                checked={cfg.enable_dashboard}
                                disabled={!canWrite}
                                onChange={(next) => patchConfig({ enable_dashboard: next })}
                              />
                            </div>
                            <div className={styles.configToggleRow}>
                              <div>
                                <b>{ct("启用 API 文档")}</b>
                                <p>{ct("在 /docs 打开 Swagger 文档。")}</p>
                              </div>
                              <Switch
                                label={ct("启用 API 文档")}
                                testId="app-config-enable-api-docs"
                                checked={cfg.enable_api_docs}
                                disabled={!canWrite}
                                onChange={(next) => patchConfig({ enable_api_docs: next })}
                              />
                            </div>
                          </div>
                        </section>

                        <section className={styles.configSection}>
                          <div className={styles.configSectionHead}>
                            <b>{ct("数据库")}</b>
                            <p>{ct("控制面数据库。SQLite 与 PostgreSQL 是两套独立连接配置；修改连接后必须重启，且保存配置本身不会迁移已有数据。")}</p>
                          </div>
                          <div className={styles.configGrid}>
                            <label className={styles.field}>
                              <span>{ct("数据库类型")}</span>
                              <select
                                data-testid="app-config-database-driver"
                                value={cfg.database.driver}
                                disabled={!canWrite}
                                onChange={(event) => patchDatabase({
                                  driver: event.target.value,
                                })}
                              >
                                <option value="sqlite">SQLite</option>
                                <option value="postgresql">PostgreSQL</option>
                              </select>
                            </label>
                            <label className={styles.field}>
                              <span>{ct("SQLite 文件")}</span>
                              <input
                                data-testid="app-config-sqlite-path"
                                value={cfg.database.sqlite_path}
                                disabled={!canWrite}
                                onChange={(event) => patchDatabase({
                                  sqlite_path: event.target.value,
                                })}
                              />
                              <p className={styles.hint}>
                                {ct("相对路径基于服务工作目录；当前生效路径：{path}", {
                                  path: configDatabasePath,
                                })}
                              </p>
                            </label>
                            <label className={styles.field}>
                              <span>{ct("PostgreSQL 连接串")}</span>
                              <input
                                data-testid="app-config-postgres-url"
                                value={cfg.database.url ?? ""}
                                disabled={!canWrite}
                                placeholder="postgresql://user:pass@127.0.0.1:5432/polyopus"
                                onChange={(event) => patchDatabase({
                                  url: event.target.value,
                                })}
                              />
                              <p className={styles.hint}>
                                {ct("仅保存 PostgreSQL 连接配置；SQLite 与 PostgreSQL 之间的数据切换请使用「存储 → 完整热迁移」或「回滚到 SQLite + 本地目录」，切换后重启生效。")}
                              </p>
                            </label>
                          </div>
                        </section>

                        <section className={styles.configSection}>
                          <div className={styles.configSectionHead}>
                            <b>TLS</b>
                            <p>{ct("证书文件与 HTTPS 开关。签发证书也可以在「应用设置 → HTTPS」中完成。")}</p>
                          </div>
                          <div className={styles.configToggleList}>
                            <div className={styles.configToggleRow}>
                              <div>
                                <b>{ct("启用 TLS")}</b>
                                <p>{ct("使用下方证书文件对外提供 HTTPS。")}</p>
                              </div>
                              <Switch
                                label={ct("启用 TLS")}
                                testId="app-config-tls-enabled"
                                checked={cfg.tls.enabled}
                                disabled={!canWrite}
                                onChange={(next) => patchTls({ enabled: next })}
                              />
                            </div>
                            <div className={styles.configToggleRow}>
                              <div>
                                <b>{ct("ACME 测试环境")}</b>
                                <p>{ct("向 Let's Encrypt 测试目录申请证书。")}</p>
                              </div>
                              <Switch
                                label={ct("ACME 测试环境")}
                                testId="app-config-tls-staging"
                                checked={cfg.tls.acme_staging}
                                disabled={!canWrite}
                                onChange={(next) => patchTls({ acme_staging: next })}
                              />
                            </div>
                          </div>
                          <div className={styles.configGrid}>
                            <label className={styles.field}>
                              <span>{ct("模式")}</span>
                              <input
                                value={cfg.tls.mode}
                                disabled={!canWrite}
                                placeholder={ct("例如 files")}
                                onChange={(event) => patchTls({ mode: event.target.value })}
                              />
                            </label>
                            <label className={styles.field}>
                              <span>{ct("HTTP 端口")}</span>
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
                              <span>{ct("证书文件")}</span>
                              <input
                                value={cfg.tls.cert_file}
                                disabled={!canWrite}
                                onChange={(event) => patchTls({
                                  cert_file: event.target.value,
                                })}
                              />
                            </label>
                            <label className={styles.field}>
                              <span>{ct("私钥文件")}</span>
                              <input
                                value={cfg.tls.key_file}
                                disabled={!canWrite}
                                onChange={(event) => patchTls({
                                  key_file: event.target.value,
                                })}
                              />
                            </label>
                            <label className={styles.field}>
                              <span>{ct("签发时间")}</span>
                              <input
                                value={cfg.tls.issued_at}
                                disabled={!canWrite}
                                onChange={(event) => patchTls({
                                  issued_at: event.target.value,
                                })}
                              />
                            </label>
                            <label className={styles.field}>
                              <span>{ct("到期时间")}</span>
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
                            <span>{ct("域名")}</span>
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
                            <p className={styles.hint}>{ct("每行一个域名。使用证书文件启用 TLS 后，执行 poly serve 时会传入证书与私钥。")}</p>
                          </label>
                        </section>
                      </div>

                      <div className={styles.configRight}>
                        <div className={styles.configRightHead}>
                          {ct("配置文件")}
                          <span />
                          <Button
                            size="sm"
                            variant="ghost"
                            onClick={() => void copyConfigJson()}
                          >
                            {ct("复制")}
                          </Button>
                        </div>
                        <div className={styles.configHintBar}>
                          {ct("保存前必须是 JSON 对象。右侧有修改时，保存以这里的内容为准，并格式化为缩进 JSON。 环境变量中的密钥不会显示在左侧表单中。")}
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
                        {ct("保存")}
                      </Button>
                      <span className={styles.muted}>
                        {ct("修改写入文件后，需要重启服务才会生效。")}
                      </span>
                      {configDirty ? (
                        <span className={`${styles.badge} ${styles.badgeAmber}`}>
                          {ct("有未保存修改")}
                        </span>
                      ) : null}
                    </div>
                  </>
                ) : null}
    </>
  );
}
