import { apiErrorMessage } from "@/lib/api/client";
import { useEffect, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { Button, Dialog, Drawer } from "@/components/ui";
import {
  connectorKeys,
  useConnectorTools,
  useCreateConnector,
  useDeleteConnector,
  useDiscoverConnector,
  useOAuthPending,
  useProbeConnector,
  useRefreshConnectorOAuth,
  useRevokeConnectorOAuth,
  useStartOAuth,
  useUpdateConnector,
  useUpdateConnectorTool,
} from "@/features/connectors/api";
import { MCP_TEMPLATE } from "@/features/connectors/mcpConfig";
import { GroupGrantPicker } from "@/features/grants/GroupGrantPicker";
import { getLocale } from "@/lib/i18n";
import { connectivityText, useConnectivityT } from "@/lib/connectivityI18n";
import type { ConnectorCatalogRow, ConnectorInstanceRow } from "@/lib/api/wire";
import styles from "./ConnectorDrawer.module.css";

interface McpServer {
  name: string;
  type: "http" | "stdio";
  url: string;
  command: string;
}

interface Props {
  open: boolean;
  /** null = create mode; initialKind picks the catalog entry. */
  instance: ConnectorInstanceRow | null;
  initialKind: string;
  /** Custom MCP create entry (HTTP / Stdio buttons); ignored when editing. */
  initialTransport?: "http" | "stdio";
  catalog: ConnectorCatalogRow[];
  onClose: () => void;
  onNotice: (message: string) => void;
  onError: (message: string) => void;
}

const CREDENTIALS: Record<string, Array<[key: string, label: string, secret?: boolean]>> = {
  webhook: [["url", "回调 URL"], ["token", "签名 Token", true]],
  github: [["client_id", "Client ID"], ["client_secret", "Client Secret", true]],
  feishu: [["app_id", "App ID"], ["app_secret", "App Secret", true]],
  imap: [["host", "IMAP Host"], ["username", "用户名"], ["password", "授权码 / 密码", true]],
};

function messageOf(error: unknown): string {
  return apiErrorMessage(error);
}

function authText(value: string): string {
  if (value === "oauth") return "OAuth";
  if (value === "token") return "Token";
  if (value === "imap") return connectivityText("IMAP / 授权码");
  return value;
}

function statusText(
  value: string,
  probed: boolean,
  executionSupported: boolean,
  authKind: string,
  authorized: boolean,
): string {
  if (value === "pending") {
    return authKind === "oauth" && !authorized
      ? connectivityText("待授权")
      : connectivityText("待探测");
  }
  if (value === "active") {
    if (!executionSupported) {
      return probed
        ? connectivityText("本地校验通过（仅保存凭证）")
        : connectivityText("仅保存凭证");
    }
    if (authKind === "oauth" && !authorized) return connectivityText("待授权");
    return probed
      ? connectivityText("已连接（远端校验通过）")
      : connectivityText("已连接");
  }
  if (value === "expired") {
    return authKind === "oauth"
      ? connectivityText("已过期（需重新授权）")
      : connectivityText("已过期");
  }
  if (value === "disabled") return connectivityText("已停用");
  if (value === "error") {
    return executionSupported
      ? connectivityText("连接失败")
      : connectivityText("配置不完整");
  }
  return value;
}

function asServers(config: unknown): McpServer[] {
  if (!config || typeof config !== "object") return [];
  const root = (config as { servers?: unknown }).servers ?? config;
  if (!root || typeof root !== "object") return [];
  return Object.entries(root as Record<string, unknown>).flatMap(([name, raw]) => {
    if (!raw || typeof raw !== "object") return [];
    const row = raw as Record<string, unknown>;
    const type = String(row.type ?? row.transport ?? "http") === "stdio" ? "stdio" : "http";
    return [{
      name,
      type,
      url: String(row.url ?? ""),
      command: String(row.command ?? ""),
    }];
  });
}

function serverConfig(servers: McpServer[]): Record<string, unknown> {
  const out: Record<string, unknown> = {};
  for (const server of servers) {
    const name = server.name.trim();
    if (!name) continue;
    out[name] = server.type === "http"
      ? { type: "http", url: server.url.trim() }
      : { type: "stdio", command: server.command.trim() };
  }
  return { servers: out };
}

/**
 * Connector instance drawer: identity, encrypted credentials (write-only),
 * default/shared switches, probe, OAuth and delete. Custom MCP instances get
 * a visual server editor plus the raw JSON view.
 */
export function ConnectorDrawer({
  open, instance, initialKind, initialTransport, catalog, onClose, onNotice, onError,
}: Props) {
  const ct = useConnectivityT();
  const locale = getLocale() === "en-US" ? "en-US" : "zh-CN";
  const queryClient = useQueryClient();
  const create = useCreateConnector();
  const update = useUpdateConnector();
  const remove = useDeleteConnector();
  const probe = useProbeConnector();
  const discover = useDiscoverConnector();
  const toggleTool = useUpdateConnectorTool();
  const startOAuth = useStartOAuth();
  const refreshOAuth = useRefreshConnectorOAuth();
  const revokeOAuth = useRevokeConnectorOAuth();
  const toolsQuery = useConnectorTools(
    instance && (instance.kind === "mcp" || instance.executionSupported)
      ? instance.instanceId : null,
  );

  const [kind, setKind] = useState(initialKind);
  const [displayName, setDisplayName] = useState("");
  const [defaultOpen, setDefaultOpen] = useState(false);
  const [allowPrivateNetwork, setAllowPrivateNetwork] = useState(false);
  const [creds, setCreds] = useState<Record<string, string>>({});
  const [mcpMode, setMcpMode] = useState<"visual" | "json">("visual");
  const [servers, setServers] = useState<McpServer[]>([
    { name: "my-mcp", type: "http", url: "", command: "" },
  ]);
  const [configText, setConfigText] = useState(MCP_TEMPLATE);
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [oauthLink, setOauthLink] = useState<
    { stateId: string; authorizeUrl: string } | null
  >(null);
  const oauthPendingQuery = useOAuthPending(oauthLink?.stateId ?? null);

  useEffect(() => {
    if (!open) return;
    const editing = instance !== null;
    const kind = instance?.kind ?? initialKind;
    setKind(kind);
    setDisplayName(instance?.displayName ?? "");
    setDefaultOpen(instance?.defaultOpen ?? false);
    setAllowPrivateNetwork(false);
    setCreds({});
    setMcpMode("visual");
    // Existing credentials never come back from the API; start blank so an
    // untouched save cannot overwrite the stored config.
    setServers(
      editing
        ? []
        : [{
          name: "my-mcp",
          type: initialTransport ?? "http",
          url: "",
          command: "",
        }],
    );
    setConfigText(editing ? "" : kind === "mcp" ? MCP_TEMPLATE : "");
    setConfirmDelete(false);
    setOauthLink(null);
  }, [open, instance, initialKind, initialTransport]);

  useEffect(() => {
    if (!oauthLink || !oauthPendingQuery.data) return;
    const status = oauthPendingQuery.data.status;
    if (status === "pending") return;
    if (status === "authorized") {
      onNotice(connectivityText("OAuth 授权成功，工具列表已刷新"));
      void queryClient.invalidateQueries({ queryKey: connectorKeys.instances });
      if (instance) {
        void queryClient.invalidateQueries({
          queryKey: connectorKeys.tools(instance.instanceId),
        });
      }
    } else {
      onError(connectivityText("OAuth 授权未完成：{status}", { status }));
    }
    setOauthLink(null);
  }, [
    oauthLink, oauthPendingQuery.data, onNotice, onError,
    queryClient, instance,
  ]);

  const effectiveKind = instance?.kind ?? kind;
  const catalogRow = catalog.find((row) => row.kind === effectiveKind);
  const isMcp = effectiveKind === "mcp";
  const executionSupported = isMcp || Boolean(
    instance?.executionSupported ?? catalogRow?.executionSupported,
  );
  const probeMode = catalogRow?.probeMode ?? instance?.probeMode ?? "local_validation";
  const probeLabel = probeMode === "remote_probe" ? ct("测试连接") : ct("校验配置");

  function switchToJson() {
    if (servers.some((server) => server.name.trim())) {
      setConfigText(JSON.stringify(serverConfig(servers), null, 2));
    }
    setMcpMode("json");
  }

  function switchToVisual() {
    if (!configText.trim()) {
      setMcpMode("visual");
      return;
    }
    try {
      const parsed = JSON.parse(configText) as Record<string, unknown>;
      const next = asServers(parsed);
      if (next.length) setServers(next);
    } catch {
      onError(ct("JSON 无法解析，保留当前可视化配置"));
    }
    setMcpMode("visual");
  }

  function buildConfig(): Record<string, unknown> | undefined {
    if (isMcp) {
      if (mcpMode === "json") {
        if (!configText.trim()) return undefined;
        try {
          return JSON.parse(configText) as Record<string, unknown>;
        } catch {
          throw new Error(ct("MCP JSON 配置无法解析"));
        }
      }
      const named = servers.filter((server) => server.name.trim());
      if (named.length === 0) return undefined;
      for (const server of named) {
        if (server.type === "http" && !server.url.trim()) {
          throw new Error(ct("{name}: 缺少 URL", { name: server.name }));
        }
        if (server.type === "stdio" && !server.command.trim()) {
          throw new Error(ct("{name}: 缺少 Command", { name: server.name }));
        }
      }
      const built = serverConfig(named);
      const map = built.servers as Record<string, unknown>;
      return Object.keys(map).length ? built : undefined;
    }
    const values: Record<string, unknown> = Object.fromEntries(
      Object.entries(creds).filter(([, value]) => value.trim() !== ""),
    );
    if (effectiveKind === "webhook" && allowPrivateNetwork) {
      values.allowPrivateNetwork = true;
    }
    if (Object.keys(values).length) return values;
    if (configText.trim() && !CREDENTIALS[effectiveKind]) {
      try {
        return JSON.parse(configText) as Record<string, unknown>;
      } catch {
        throw new Error(ct("配置 JSON 无法解析"));
      }
    }
    return undefined;
  }

  function save() {
    if (!displayName.trim()) {
      onError(ct("显示名称不能为空"));
      return;
    }
    let config: Record<string, unknown> | undefined;
    try {
      config = buildConfig();
    } catch (err) {
      onError(messageOf(err));
      return;
    }
    if (instance) {
      update.mutate(
        {
          instanceId: instance.instanceId,
          displayName: displayName.trim(),
          defaultOpen,
          ...(config ? { config } : {}),
        },
        {
          onSuccess: () => {
            onNotice(ct("已保存连接 {name}", { name: displayName.trim() }));
            onClose();
          },
          onError: (err) => onError(messageOf(err)),
        },
      );
      return;
    }
    create.mutate(
      {
        kind: effectiveKind,
        displayName: displayName.trim(),
        config: config ?? {},
        defaultOpen,
        shared: false,
      },
      {
        onSuccess: (created) => {
          onNotice(ct("已创建连接 {name}", { name: created.displayName }));
          onClose();
        },
        onError: (err) => onError(messageOf(err)),
      },
    );
  }

  function test() {
    if (!instance) return;
    probe.mutate(instance.instanceId, {
      onSuccess: (result) =>
        result.ok
          ? onNotice(
            ct("{name} {message}", {
              name: instance.displayName,
              message: result.message ?? ct("本地配置校验通过；未发起远端连接或认证"),
            }),
          )
          : onError(
            ct("{name}: {error}", {
              name: instance.displayName,
              error: result.error ?? ct("配置不完整"),
            }),
          ),
      onError: (err) => onError(messageOf(err)),
    });
  }

  function discoverTools() {
    if (!instance) return;
    discover.mutate(instance.instanceId, {
      onSuccess: (result) => {
        if (result.errors.length) {
          onError(result.errors.map((item) => `${item.server}: ${item.error}`).join(ct("；")));
        } else {
          onNotice(instance.kind === "webhook"
            ? ct("已刷新 {n} 个 Webhook 工具", { n: result.items.length })
            : ct("发现 {n} 个工具", { n: result.items.length }));
        }
      },
      onError: (err) => onError(messageOf(err)),
    });
  }

  function startOAuthFlow() {
    if (!instance) return;
    startOAuth.mutate(
      { kind: effectiveKind, instanceId: instance.instanceId },
      {
        onSuccess: (started) => {
          setOauthLink({
            stateId: started.stateId,
            authorizeUrl: started.authorizeUrl,
          });
          onNotice(ct("已打开 OAuth 授权页，请在浏览器中完成授权"));
          try {
            window.open(started.authorizeUrl, "_blank", "noopener,noreferrer");
          } catch {
            // Popup blocked: the link below remains available.
          }
        },
        onError: (err) => onError(messageOf(err)),
      },
    );
  }

  function refreshOAuthFlow() {
    if (!instance) return;
    refreshOAuth.mutate(instance.instanceId, {
      onSuccess: () => onNotice(
        ct("已刷新 {name} 的访问令牌", { name: instance.displayName }),
      ),
      onError: (err) => onError(messageOf(err)),
    });
  }

  function revokeOAuthFlow() {
    if (!instance) return;
    revokeOAuth.mutate(instance.instanceId, {
      onSuccess: () => onNotice(
        ct("已撤销 {name} 的授权", { name: instance.displayName }),
      ),
      onError: (err) => onError(messageOf(err)),
    });
  }

  function setToolEnabled(toolKey: string, enabled: boolean) {
    if (!instance) return;
    toggleTool.mutate(
      { instanceId: instance.instanceId, toolKey, enabled },
      {
        onSuccess: () => onNotice(
          ct(enabled ? "已启用工具 {toolKey}" : "已停用工具 {toolKey}", { toolKey }),
        ),
        onError: (err) => onError(messageOf(err)),
      },
    );
  }

  return (
    <>
      <Drawer
        open={open}
        onOpenChange={(next) => { if (!next) onClose(); }}
        title={instance
          ? instance.displayName
          : ct("添加{name}", { name: catalogRow?.name ?? ct("连接器") })}
        description={
          instance
            ? ct("{name} · {auth} · {tools}", {
              name: catalogRow?.name ?? instance.kind,
              auth: authText(instance.authKind),
              tools: executionSupported
                ? ct("{n} 个工具", { n: instance.toolsCount })
                : ct("仅保存凭证"),
            })
            : probeMode === "remote_probe"
              ? ct("凭证加密保存且只写不读；连接测试会校验远端授权并发现工具。")
              : ct("凭证加密保存且只写不读；校验配置只检查必填字段与 JSON 形状，不发起远端连接。")
        }
        width={600}
        footer={
          <>
            {instance ? (
              <>
                <Button variant="ghost" size="sm" onClick={test} loading={probe.isPending}>
                  {probeLabel}
                </Button>
                <Button
                  variant="ghost"
                  size="sm"
                  className={styles.danger}
                  onClick={() => setConfirmDelete(true)}
                >
                  {ct("删除")}
                </Button>
              </>
            ) : null}
            <span className={styles.flex} />
            <Button variant="secondary" onClick={onClose}>{ct("取消")}</Button>
            <Button
              data-testid="connector-save"
              loading={create.isPending || update.isPending}
              onClick={save}
            >
              {instance ? ct("保存") : ct("创建连接")}
            </Button>
          </>
        }
      >
        <div className={styles.form}>
          {!instance ? (
            <label className={styles.field}>
              {ct("连接器类型")}
              <select
                data-testid="connector-kind"
                value={kind}
                onChange={(event) => setKind(event.target.value)}
              >
                {catalog.map((row) => (
                  <option key={row.catalogId} value={row.kind}>{row.name}</option>
                ))}
              </select>
            </label>
          ) : null}

          <label className={styles.field}>
            {ct("显示名称")}
            <input
              data-testid="connector-name"
              value={displayName}
              onChange={(event) => setDisplayName(event.target.value)}
            />
          </label>

          {instance ? (
            <div className={styles.stateGrid}>
              <div>
                <span>{ct("认证方式")}</span>
                <b>{authText(instance.authKind)}</b>
              </div>
              <div>
                <span>{ct("状态")}</span>
                <b>
                  {statusText(
                    instance.status, instance.lastProbeAt !== null,
                    executionSupported, instance.authKind,
                    Boolean(instance.authorized),
                  )}
                </b>
              </div>
              <div>
                <span>{ct("工具")}</span>
                <b>
                  {executionSupported
                    ? ct("{n} 个", { n: instance.toolsCount })
                    : ct("尚未接入")}
                </b>
              </div>
            </div>
          ) : null}

          {instance && executionSupported ? (
            <section className={styles.discovered} data-testid="connector-tools">
              <div className={styles.discoveredHead}>
                <div>
                  <b>{ct("可调用工具")}</b>
                  <span>
                    {toolsQuery.data
                      ? ct("{total} 个 · {enabled} 启用 · 调用前按策略审批", {
                        total: toolsQuery.data.items.length,
                        enabled: toolsQuery.data.items.filter(
                          (tool) => tool.enabled !== false,
                        ).length,
                      })
                      : ct("{total} 个 · 调用前按策略审批", {
                        total: instance.toolsCount,
                      })}
                  </span>
                </div>
                <Button
                  size="sm"
                  variant="secondary"
                  data-testid="connector-discover"
                  loading={discover.isPending}
                  onClick={discoverTools}
                >
                  {instance.kind === "mcp" ? ct("发现工具") : ct("刷新工具")}
                </Button>
              </div>
              {toolsQuery.isLoading ? (
                <p className={styles.hint}>{ct("读取已发现工具…")}</p>
              ) : toolsQuery.data?.items.length ? (
                <div className={styles.toolList}>
                  {toolsQuery.data.items.map((tool) => (
                    <div key={tool.toolKey} className={styles.toolRow} data-testid="connector-tool">
                      <div className={styles.toolIdentity}>
                        <b>{tool.toolName}</b>
                        <span>{tool.server}</span>
                      </div>
                      <p>{tool.description || ct("无描述")}</p>
                      <label
                        className={styles.toolToggle}
                        title={tool.enabled === false
                          ? ct("已停用：模型看不到该工具")
                          : ct("启用：模型可调用该工具")}
                      >
                        <input
                          type="checkbox"
                          data-testid="connector-tool-toggle"
                          checked={tool.enabled !== false}
                          disabled={toggleTool.isPending}
                          onChange={(event) =>
                            setToolEnabled(tool.toolKey, event.target.checked)}
                        />
                        {tool.enabled === false ? ct("停用") : ct("启用")}
                      </label>
                    </div>
                  ))}
                </div>
              ) : (
                <p className={styles.hint}>
                  {instance.kind === "mcp"
                    ? ct("还没有发现工具。保存连接后点击「发现工具」，会把 MCP 的 tools/list 注册到当前租户。")
                    : ct("还没有注册工具。请先完善配置后点击「刷新工具」。")}
                </p>
              )}
            </section>
          ) : null}

          {isMcp ? (
            <>
              <div className={styles.modeTabs} role="tablist" aria-label={ct("MCP 配置视图")}>
                <button
                  type="button"
                  role="tab"
                  aria-selected={mcpMode === "visual"}
                  className={`${styles.modeTab} ${mcpMode === "visual" ? styles.modeOn : ""}`}
                  onClick={switchToVisual}
                >
                  {ct("可视化")}
                </button>
                <button
                  type="button"
                  role="tab"
                  aria-selected={mcpMode === "json"}
                  className={`${styles.modeTab} ${mcpMode === "json" ? styles.modeOn : ""}`}
                  onClick={switchToJson}
                >
                  {"</>"} JSON
                </button>
                <span className={styles.flex} />
                <span className={styles.hint}>{ct("配置只写不读；编辑时留空保持原值")}</span>
              </div>

              {mcpMode === "visual" ? (
                <div className={styles.servers}>
                  {instance ? (
                    <p className={styles.hint}>
                      {ct("已保存的配置不会回显；添加 Server 后保存会覆盖原配置，直接保存则保持不变。")}
                    </p>
                  ) : null}
                  {servers.length === 0 ? (
                    <p className={styles.hint}>
                      {ct("还没有 Server，点下面的按钮添加一个。")}
                    </p>
                  ) : null}
                  {servers.map((server, index) => (
                    <div key={index} className={styles.serverRow} data-testid="mcp-server-row">
                      <input
                        aria-label={ct("Server {n} 名称", { n: index + 1 })}
                        placeholder={ct("server 名称")}
                        value={server.name}
                        onChange={(event) => setServers((current) =>
                          current.map((item, i) =>
                            i === index ? { ...item, name: event.target.value } : item))}
                      />
                      <select
                        aria-label={ct("Server {n} 类型", { n: index + 1 })}
                        value={server.type}
                        onChange={(event) => setServers((current) =>
                          current.map((item, i) =>
                            i === index
                              ? { ...item, type: event.target.value as "http" | "stdio" }
                              : item))}
                      >
                        <option value="http">HTTP</option>
                        <option value="stdio">Stdio</option>
                      </select>
                      {server.type === "http" ? (
                        <input
                          aria-label={ct("Server {n} URL", { n: index + 1 })}
                          placeholder="https://mcp.example.com/mcp"
                          value={server.url}
                          onChange={(event) => setServers((current) =>
                            current.map((item, i) =>
                              i === index ? { ...item, url: event.target.value } : item))}
                        />
                      ) : (
                        <input
                          aria-label={ct("Server {n} Command", { n: index + 1 })}
                          placeholder="npx -y my-mcp-server"
                          value={server.command}
                          onChange={(event) => setServers((current) =>
                            current.map((item, i) =>
                              i === index ? { ...item, command: event.target.value } : item))}
                        />
                      )}
                      <button
                        type="button"
                        aria-label={ct("移除 Server {n}", { n: index + 1 })}
                        onClick={() => setServers((current) =>
                          current.filter((_, i) => i !== index))}
                      >
                        ×
                      </button>
                    </div>
                  ))}
                  <Button
                    size="sm"
                    variant="secondary"
                    data-testid="mcp-add-server"
                    onClick={() => setServers((current) => [
                      ...current,
                      { name: `server-${current.length + 1}`, type: "http", url: "", command: "" },
                    ])}
                  >
                    {ct("＋ 添加 Server")}
                  </Button>
                </div>
              ) : (
                <label className={styles.field}>
                  {ct("MCP 配置 JSON")}
                  <textarea
                    data-testid="connector-config"
                    className={styles.mono}
                    rows={12}
                    value={configText}
                    placeholder={
                      instance
                        ? ct("留空保持已保存的配置；填写后保存会覆盖")
                        : ct("粘贴 MCP 配置 JSON")
                    }
                    onChange={(event) => setConfigText(event.target.value)}
                  />
                  <span className={styles.hint}>
                    {ct("支持 HTTP / Stdio；也接受顶层 name→server 的简写。")}
                  </span>
                </label>
              )}
            </>
          ) : (
            <>
              <div className={styles.credGrid}>
                {(CREDENTIALS[effectiveKind] ?? []).map(([key, label, secret]) => (
                  <label key={key} className={styles.field}>
                    {ct(label)}
                    <input
                      type={secret ? "password" : "text"}
                      value={creds[key] ?? ""}
                      placeholder={instance?.configured
                        ? ct("已保存；留空保持不变")
                        : ""}
                      onChange={(event) => setCreds((current) => ({
                        ...current, [key]: event.target.value,
                      }))}
                    />
                  </label>
                ))}
              </div>
              {!CREDENTIALS[effectiveKind] ? (
                <label className={styles.field}>
                  {ct("配置 JSON（只写）")}
                  <textarea
                    data-testid="connector-config"
                    className={styles.mono}
                    rows={8}
                    value={configText}
                    onChange={(event) => setConfigText(event.target.value)}
                  />
                </label>
              ) : (
                <p className={styles.hint}>
                  {ct("已有凭证已加密保存且不会回显；留空字段保持原值。")}
                </p>
              )}
              {effectiveKind === "webhook" ? (
                <>
                  <label className={styles.check}>
                    <input
                      type="checkbox"
                      data-testid="connector-allow-private"
                      checked={allowPrivateNetwork}
                      onChange={(event) => setAllowPrivateNetwork(event.target.checked)}
                    />
                    {ct("允许访问本机/内网地址（仅可信联调）")}
                  </label>
                  <p className={styles.hint}>
                    {ct("调用 webhook.send 会真实 POST 到该 URL；默认阻止回环/私网/保留地址。")}
                  </p>
                </>
              ) : null}
            </>
          )}

          <div className={styles.switches}>
            <label className={styles.check}>
              <input
                type="checkbox"
                checked={defaultOpen}
                onChange={(event) => setDefaultOpen(event.target.checked)}
              />
              {ct("对话默认选中")}
            </label>
          </div>

          <GroupGrantPicker
            resourceType="connector"
            resourceKey={instance?.instanceId ?? null}
            canEdit={instance !== null}
            onNotice={onNotice}
            onError={onError}
          />

          {!executionSupported ? (
            <div className={styles.oauth} data-testid="connector-credential-only">
              <div>
                <b>{ct("仅凭证记录（尚未接入工具执行）")}</b>
                <span>
                  {catalogRow?.note ?? instance?.capabilityNote
                    ?? ct("当前不会向第三方发起请求，专家也无法调用该连接器的工具。")}
                  {ct("校验配置只检查本地必填项，不代表远端授权成功。")}
                </span>
              </div>
              <span className={styles.hint}>v1.1</span>
            </div>
          ) : null}

          {instance?.authKind === "oauth" ? (
            <div className={styles.oauth} data-testid="connector-oauth">
              <div>
                <b>
                  {instance.authorized ? ct("OAuth 已授权") : ct("OAuth 尚未授权")}
                </b>
                <span data-testid="connector-oauth-status">
                  {instance.authorized
                    ? ct("账号 {account} · 令牌到期 {expires} · scopes {scopes}{expired}", {
                      account: instance.providerAccount || "—",
                      expires: instance.tokenExpiresAt
                        ? new Date(instance.tokenExpiresAt * 1000).toLocaleString(locale)
                        : ct("未知"),
                      scopes: (instance.scopes ?? []).join(" ") || "—",
                      expired: instance.tokenExpired ? ct(" · 令牌已过期") : "",
                    })
                    : ct("使用 OAuth2 + PKCE 授权；完成后自动加密保存令牌并发现工具。")}
                  {instance.lastError
                    ? ct(" · 最近错误：{error}", { error: instance.lastError })
                    : ""}
                </span>
                {oauthLink ? (
                  <a
                    href={oauthLink.authorizeUrl}
                    target="_blank"
                    rel="noreferrer"
                    data-testid="connector-oauth-link"
                  >
                    {ct("在新窗口打开授权页")}
                  </a>
                ) : null}
                {oauthPendingQuery.data ? (
                  <span data-testid="connector-oauth-pending">
                    {ct("授权状态：{status}", { status: oauthPendingQuery.data.status })}
                  </span>
                ) : null}
              </div>
              <div className={styles.oauthActions}>
                <Button
                  size="sm"
                  variant="secondary"
                  data-testid="connector-oauth-start"
                  loading={startOAuth.isPending}
                  onClick={startOAuthFlow}
                >
                  {instance.authorized ? ct("重新授权") : ct("OAuth 授权")}
                </Button>
                {instance.authorized ? (
                  <>
                    <Button
                      size="sm"
                      variant="ghost"
                      data-testid="connector-oauth-refresh"
                      loading={refreshOAuth.isPending}
                      onClick={refreshOAuthFlow}
                    >
                      {ct("刷新令牌")}
                    </Button>
                    <Button
                      size="sm"
                      variant="ghost"
                      className={styles.danger}
                      data-testid="connector-oauth-revoke"
                      loading={revokeOAuth.isPending}
                      onClick={revokeOAuthFlow}
                    >
                      {ct("撤销授权")}
                    </Button>
                  </>
                ) : null}
              </div>
            </div>
          ) : null}
        </div>
      </Drawer>

      <Dialog
        open={confirmDelete}
        onOpenChange={setConfirmDelete}
        title={ct("删除连接")}
        description={ct("删除后对话中将无法再选择该连接器，历史会话不受影响。")}
        footer={
          <>
            <Button variant="secondary" onClick={() => setConfirmDelete(false)}>
              {ct("取消")}
            </Button>
            <Button
              variant="danger"
              loading={remove.isPending}
              onClick={() => {
                if (!instance) return;
                remove.mutate(instance.instanceId, {
                  onSuccess: () => {
                    onNotice(ct("已删除连接 {name}", { name: instance.displayName }));
                    setConfirmDelete(false);
                    onClose();
                  },
                  onError: (err) => onError(messageOf(err)),
                });
              }}
            >
              {ct("删除")}
            </Button>
          </>
        }
      >
        <p>{ct("确定删除「{name}」？", { name: instance?.displayName ?? "" })}</p>
      </Dialog>
    </>
  );
}
