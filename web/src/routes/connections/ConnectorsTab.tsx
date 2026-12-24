/**
 * Connections → Connectors (V1-14), laid out like the prototype: enabled
 * instances as a card grid, a category-filtered built-in catalog, and custom
 * MCP servers with visual / JSON editing. Credentials stay write-only.
 */

import { useEffect, useState } from "react";
import { useSearchParams } from "react-router";
import { Button, Dialog, ErrorState, Loading, Tabs, useToastFeedback } from "@/components/ui";
import { useCan } from "@/lib/auth/permissions";
import { useSession } from "@/lib/auth/session";
import paths from "@/layouts/icons";
import {
  useConnectorCatalog,
  useConnectorInstances,
  useCreateConnector,
  useDeleteConnector,
  useImportOpenApi,
  useProbeConnector,
  useUpdateConnector,
} from "@/features/connectors/api";
import { ConnectorDrawer } from "@/features/connectors/components/ConnectorDrawer";
import { MCP_TEMPLATE, parseMcpConfig } from "@/features/connectors/mcpConfig";
import type { ConnectorInstanceRow } from "@/lib/api/wire";
import styles from "./ConnectorsTab.module.css";

type SubTab = "enabled" | "builtin" | "custom";

const CATEGORY_ORDER = ["办公协作", "开发协作", "通讯与效率", "自托管 / 扩展"];

const KIND_META: Record<
  string,
  { label: string; category: string; desc: string; tone: string }
> = {
  feishu: {
    label: "飞书",
    category: "办公协作",
    desc: "OAuth2 授权后读取用户信息并发送文本消息",
    tone: "blue",
  },
  github: {
    label: "GitHub",
    category: "开发协作",
    desc: "OAuth2 授权后读取用户/仓库/Issue 信息",
    tone: "slate",
  },
  imap: {
    label: "邮箱",
    category: "通讯与效率",
    desc: "连接 IMAP 邮箱后读取文件夹与最近邮件",
    tone: "amber",
  },
  webhook: {
    label: "Webhook",
    category: "自托管 / 扩展",
    desc: "发送 JSON 事件到配置 URL，支持 HMAC 签名与 SSRF 防护",
    tone: "teal",
  },
  mcp: {
    label: "MCP",
    category: "自托管 / 扩展",
    desc: "HTTP / Stdio 自定义服务，可发现并调用工具",
    tone: "violet",
  },
  openapi: {
    label: "OpenAPI",
    category: "自托管 / 扩展",
    desc: "导入 OpenAPI 3.x / Swagger 2.0 文档为可调用工具（base URL 与鉴权可配）",
    tone: "teal",
  },
};

const AVATAR_TONE: Record<string, string> = {
  blue: styles.avatarBlue,
  slate: styles.avatarSlate,
  amber: styles.avatarAmber,
  teal: styles.avatarTeal,
  violet: styles.avatarViolet,
};

function Glyph({ name, size = 22 }: { name: keyof typeof paths; size?: number }) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.7"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      <path d={paths[name]} />
    </svg>
  );
}

function messageOf(error: unknown): string {
  return error instanceof Error ? error.message : "操作失败";
}

function initials(name: string): string {
  return (name || "?").trim().slice(0, 1).toUpperCase();
}

function kindMeta(kind: string) {
  return (
    KIND_META[kind] ?? {
      label: kind,
      category: "其他",
      desc: "自定义连接",
      tone: "blue",
    }
  );
}

function authLabel(authKind: string): string {
  if (authKind === "oauth") return "OAuth";
  if (authKind === "token") return "Token";
  if (authKind === "imap") return "IMAP";
  return authKind;
}

function credentialLabel(authKind: string): string {
  if (authKind === "oauth") return "OAuth";
  if (authKind === "token") return "Token";
  if (authKind === "imap") return "IMAP / 授权码";
  return authKind;
}

function instanceDesc(row: ConnectorInstanceRow): string {
  if (!row.configured) return "凭证未配置；请先填写配置";
  if (row.kind === "mcp") return "自定义 MCP · HTTP / Stdio · 校验仅本地配置";
  if (row.status === "pending") {
    return row.authKind === "oauth"
      ? "等待 OAuth 授权与工具发现"
      : "等待连接探测与工具发现";
  }
  if (row.status === "error") return row.lastError || "连接探测失败";
  if (row.executionSupported === false) return `${kindMeta(row.kind).desc} · 仅保存凭证`;
  if (row.providerAccount) {
    return `${kindMeta(row.kind).desc} · 已连接 ${row.providerAccount}`;
  }
  return `${kindMeta(row.kind).desc} · ${authLabel(row.authKind)}`;
}

function instanceStatus(row: ConnectorInstanceRow): { label: string; cls: string } {
  if (!row.configured) return { label: "待配置", cls: styles.tagAmber };
  if (row.status === "pending") {
    return {
      label: row.authKind === "oauth" ? "待授权" : "待探测",
      cls: styles.tagAmber,
    };
  }
  if (row.status === "error") return { label: "连接失败", cls: styles.tagRed };
  if (row.status === "expired") {
    return {
      label: row.authKind === "oauth" ? "已过期（需重新授权）" : "已过期",
      cls: styles.tagAmber,
    };
  }
  if (row.status === "disabled") return { label: "已停用", cls: styles.tagNeutral };
  const credentialOnly = row.executionSupported === false || row.credentialOnly === true;
  if (credentialOnly) {
    return !row.lastProbeAt
      ? { label: "仅保存凭证", cls: styles.tagNeutral }
      : { label: "本地校验通过 · 仅凭证", cls: styles.tagNeutral };
  }
  if (!row.lastProbeAt) return { label: "待测试", cls: styles.tagNeutral };
  return { label: "已连接", cls: styles.tagGreen };
}

function probeLabel(row: ConnectorInstanceRow): string {
  return row.probeMode === "remote_probe" ? "测试连接" : "校验配置";
}

function AddCard({
  title,
  hint,
  testId,
  disabled,
  onClick,
}: {
  title: string;
  hint: string;
  testId: string;
  disabled?: boolean;
  onClick: () => void;
}) {
  return (
    <button
      type="button"
      className={styles.addCard}
      data-testid={testId}
      disabled={disabled}
      onClick={onClick}
    >
      <span className={styles.addGlyph}>
        <Glyph name="plus" />
      </span>
      <b>{title}</b>
      <p>{hint}</p>
    </button>
  );
}

export function ConnectorsTab({
  openMcpRequest,
  onMcpOpened,
}: {
  openMcpRequest: boolean;
  onMcpOpened: () => void;
}) {
  const catalogQuery = useConnectorCatalog();
  const instancesQuery = useConnectorInstances();
  const create = useCreateConnector();
  const probe = useProbeConnector();
  const update = useUpdateConnector();
  const remove = useDeleteConnector();
  const importOpenApi = useImportOpenApi();
  const canWrite = useCan("connector:write");
  const canAdmin = useCan("admin:write");
  const { user } = useSession();
  const userId = user?.userId ?? "";
  const canManage = (row: ConnectorInstanceRow) =>
    canWrite && row.ownerId === userId;

  const [params, setParams] = useSearchParams();
  const subParam = params.get("sub");
  const subTab: SubTab = subParam === "builtin" || subParam === "custom"
    ? subParam
    : "enabled";
  const setSubTab = (next: SubTab) => {
    const query = new URLSearchParams(params);
    if (next === "enabled") query.delete("sub");
    else query.set("sub", next);
    setParams(query, { replace: true });
  };
  const [category, setCategory] = useState("全部");
  const [mcpMode, setMcpMode] = useState<"visual" | "json">("visual");
  const [jsonText, setJsonText] = useState(MCP_TEMPLATE);
  const [jsonError, setJsonError] = useState<string | null>(null);
  const [pendingDelete, setPendingDelete] = useState<ConnectorInstanceRow | null>(null);
  const [openApiOpen, setOpenApiOpen] = useState(false);
  const [openApiUrl, setOpenApiUrl] = useState("");
  const [openApiSpec, setOpenApiSpec] = useState("");
  const [openApiName, setOpenApiName] = useState("");
  const [openApiBaseUrl, setOpenApiBaseUrl] = useState("");
  const [openApiAuthType, setOpenApiAuthType] = useState("none");
  const [openApiToken, setOpenApiToken] = useState("");
  const [openApiKeyName, setOpenApiKeyName] = useState("X-API-Key");
  const [openApiKeyLocation, setOpenApiKeyLocation] = useState<"header" | "query">("header");
  const [openApiAllowPrivate, setOpenApiAllowPrivate] = useState(false);
  const [openApiError, setOpenApiError] = useState<string | null>(null);
  const [drawer, setDrawer] = useState<{
    instance: ConnectorInstanceRow | null;
    kind: string;
    transport?: "http" | "stdio";
  } | null>(null);
  const { setNotice, setError } = useToastFeedback();

  // Header "添加自定义 MCP" lives on the page shell; a pending request opens
  // the drawer even when this tab just mounted, then clears itself.
  useEffect(() => {
    if (!openMcpRequest) return;
    setNotice(null);
    setError(null);
    setDrawer({ instance: null, kind: "mcp", transport: "http" });
    onMcpOpened();
  }, [openMcpRequest, onMcpOpened, setNotice, setError]);

  const catalog = catalogQuery.data?.items ?? [];
  const instances = instancesQuery.data?.items ?? [];
  const builtinCatalog = catalog.filter((item) => item.kind !== "mcp");
  const customInstances = instances.filter((row) => row.kind === "mcp");

  const availableCategories = Array.from(
    new Set(builtinCatalog.map((item) => kindMeta(item.kind).category)),
  );
  const categories = [
    ...CATEGORY_ORDER.filter((name) => availableCategories.includes(name)),
    ...availableCategories.filter((name) => !CATEGORY_ORDER.includes(name)),
  ];
  const visibleCatalog = builtinCatalog.filter(
    (item) =>
      category === "全部" || kindMeta(item.kind).category === category,
  );

  function openOpenApiImport() {
    setNotice(null);
    setError(null);
    setOpenApiError(null);
    setOpenApiOpen(true);
  }

  async function submitOpenApiImport() {
    setOpenApiError(null);
    let parsedSpec: unknown = undefined;
    if (openApiSpec.trim()) {
      try {
        parsedSpec = JSON.parse(openApiSpec);
      } catch {
        setOpenApiError("内联 OpenAPI 文档不是合法 JSON");
        return;
      }
    }
    if (!openApiUrl.trim() && parsedSpec === undefined) {
      setOpenApiError("请填写 OpenAPI 文档 URL 或粘贴 JSON 文档");
      return;
    }
    let auth: Record<string, unknown> = { type: "none" };
    try {
      if (openApiAuthType === "bearer") {
        if (!openApiToken.trim()) throw new Error("请填写 Bearer Token");
        auth = { type: "bearer", token: openApiToken.trim() };
      } else if (openApiAuthType === "apiKey") {
        if (!openApiToken.trim()) throw new Error("请填写 API Key");
        auth = {
          type: "apiKey",
          apiKey: openApiToken.trim(),
          in: openApiKeyLocation,
          ...(openApiKeyLocation === "header"
            ? { headerName: openApiKeyName.trim() || "X-API-Key" }
            : { queryName: openApiKeyName.trim() || "api_key" }),
        };
      } else if (openApiAuthType === "basic") {
        const [username, password = ""] = openApiToken.split(":", 2);
        if (!username.trim()) throw new Error("请按 用户名:密码 填写 Basic 凭据");
        auth = { type: "basic", username: username.trim(), password };
      }
    } catch (err) {
      setOpenApiError(messageOf(err));
      return;
    }
    try {
      const result = await importOpenApi.mutateAsync({
        url: openApiUrl.trim() || undefined,
        spec: parsedSpec,
        name: openApiName.trim() || undefined,
        baseUrl: openApiBaseUrl.trim() || undefined,
        allowPrivateNetwork: openApiAllowPrivate,
        auth,
      });
      setNotice(
        `已导入 ${result.tools.length} 个 OpenAPI 工具${
          result.warnings.length ? `（${result.warnings.length} 条提示）` : ""
        }`,
      );
      setOpenApiOpen(false);
      setOpenApiUrl("");
      setOpenApiSpec("");
      setOpenApiName("");
      setOpenApiBaseUrl("");
      setOpenApiAuthType("none");
      setOpenApiToken("");
      setOpenApiAllowPrivate(false);
      setSubTab("enabled");
    } catch (err) {
      setOpenApiError(messageOf(err));
    }
  }

  function openCreate(kind: string, transport?: "http" | "stdio") {
    setNotice(null);
    setError(null);
    setDrawer({ instance: null, kind, transport });
  }

  function openInstance(row: ConnectorInstanceRow) {
    setNotice(null);
    setError(null);
    setDrawer({ instance: row, kind: row.kind });
  }

  function probeRow(row: ConnectorInstanceRow) {
    probe.mutate(row.instanceId, {
      onSuccess: (data) =>
        data.ok
          ? setNotice(
            `${row.displayName} ${
              data.message ?? "本地配置校验通过；未发起远端连接或认证"
            }`,
          )
          : setError(`${row.displayName}: ${data.error ?? "配置不完整"}`),
      onError: (err) => setError(messageOf(err)),
    });
  }

  function toggleDefault(row: ConnectorInstanceRow) {
    update.mutate(
      { instanceId: row.instanceId, defaultOpen: !row.defaultOpen },
      {
        onSuccess: () =>
          setNotice(
            row.defaultOpen
              ? `已取消 ${row.displayName} 的默认打开`
              : `已将 ${row.displayName} 设为默认打开`,
          ),
        onError: (err) => setError(messageOf(err)),
      },
    );
  }

  function validateJson() {
    setNotice(null);
    const parsed = parseMcpConfig(jsonText);
    if ("error" in parsed) {
      setJsonError(parsed.error);
      return;
    }
    setJsonError(null);
    setNotice(
      `格式有效（${parsed.serverNames.length} 个 server）；保存后可在实例里校验配置或发现工具`,
    );
  }

  function saveJson() {
    setNotice(null);
    const parsed = parseMcpConfig(jsonText);
    if ("error" in parsed) {
      setJsonError(parsed.error);
      return;
    }
    setJsonError(null);
    create.mutate(
      {
        kind: "mcp",
        displayName: parsed.name,
        config: parsed.config,
        defaultOpen: false,
        shared: false,
      },
      {
        onSuccess: (created) => {
          setNotice(`已创建连接 ${created.displayName}`);
          setMcpMode("visual");
          setSubTab("custom");
        },
        onError: (err) => setJsonError(messageOf(err)),
      },
    );
  }

  function renderEnabledCard(row: ConnectorInstanceRow) {
    const meta = kindMeta(row.kind);
    const status = instanceStatus(row);
    const manageable = canManage(row);
    return (
      <article key={row.instanceId} className={styles.card} data-testid="connector-row">
        <div className={styles.cardTop}>
          <span className={`${styles.avatar} ${AVATAR_TONE[meta.tone] ?? styles.avatarBlue}`}>
            {initials(row.displayName)}
          </span>
          <div className={styles.identity}>
            <div className={styles.nameRow}>
              <b>{row.displayName}</b>
              <span className={`${styles.tag} ${status.cls}`}>{status.label}</span>
            </div>
            <span className={styles.desc}>{instanceDesc(row)}</span>
          </div>
          <span className={styles.tools} data-testid="connector-card-mode">
            {row.executionSupported === false ? "仅保存凭证" : `${row.toolsCount} 工具`}
          </span>
        </div>
        <div className={styles.metaRow}>
          {row.defaultOpen ? (
            <span className={`${styles.tag} ${styles.tagBlue}`}>默认打开</span>
          ) : (
            <span className={`${styles.tag} ${styles.tagNeutral}`}>手动选择</span>
          )}
          <span className={`${styles.tag} ${styles.tagOutline}`}>
            {row.shared ? "共享" : "仅自己"}
          </span>
          {row.shared && !manageable ? (
            <span className={`${styles.tag} ${styles.tagNeutral}`}>只读</span>
          ) : null}
        </div>
        <div className={styles.foot}>
          <Button
            size="sm"
            variant="outline"
            data-testid="connector-open"
            disabled={!manageable}
            onClick={() => openInstance(row)}
          >
            配置
          </Button>
          <Button
            size="sm"
            variant="ghost"
            data-testid="connector-probe"
            disabled={!manageable}
            onClick={() => probeRow(row)}
          >
            {probeLabel(row)}
          </Button>
          <span className={styles.spacer} />
          <Button
            size="sm"
            variant="ghost"
            data-testid="connector-default"
            disabled={!manageable || update.isPending}
            onClick={() => toggleDefault(row)}
          >
            {row.defaultOpen ? "取消默认" : "设为默认"}
          </Button>
          <Button
            size="sm"
            variant="ghost"
            className={styles.dangerText}
            data-testid="connector-delete"
            disabled={!manageable}
            onClick={() => setPendingDelete(row)}
          >
            删除
          </Button>
        </div>
      </article>
    );
  }

  function renderCustomCard(row: ConnectorInstanceRow) {
    const status = instanceStatus(row);
    const manageable = canManage(row);
    return (
      <article key={row.instanceId} className={styles.card} data-testid="connector-row">
        <div className={styles.cardTop}>
          <span className={`${styles.avatar} ${styles.avatarViolet}`}>
            {initials(row.displayName)}
          </span>
          <div className={styles.identity}>
            <div className={styles.nameRow}>
              <b>{row.displayName}</b>
              <span className={`${styles.tag} ${status.cls}`}>{status.label}</span>
            </div>
            <span className={styles.desc}>
              {row.configured
                ? "自定义 MCP · HTTP / Stdio · 校验仅本地配置"
                : "还没有 server，保存后可校验配置"}
            </span>
          </div>
          <span className={styles.tools}>{row.toolsCount} 工具</span>
        </div>
        <div className={styles.metaRow}>
          <span className={`${styles.tag} ${styles.tagOutline}`}>MCP</span>
          <span className={`${styles.tag} ${styles.tagOutline}`}>HTTP / Stdio</span>
          <span className={`${styles.tag} ${styles.tagOutline}`}>
            {row.shared ? "共享" : "仅自己"}
          </span>
          {row.shared && !manageable ? (
            <span className={`${styles.tag} ${styles.tagNeutral}`}>只读</span>
          ) : null}
          {row.defaultOpen ? (
            <span className={`${styles.tag} ${styles.tagBlue}`}>默认打开</span>
          ) : null}
        </div>
        <div className={styles.foot}>
          <Button
            size="sm"
            variant="outline"
            data-testid="connector-open"
            disabled={!manageable}
            onClick={() => openInstance(row)}
          >
            编辑
          </Button>
          <Button
            size="sm"
            variant="ghost"
            data-testid="connector-probe"
            disabled={!manageable}
            onClick={() => probeRow(row)}
          >
            校验配置
          </Button>
          <span className={styles.spacer} />
          <Button
            size="sm"
            variant="ghost"
            className={styles.dangerText}
            data-testid="connector-delete"
            disabled={!manageable}
            onClick={() => setPendingDelete(row)}
          >
            删除
          </Button>
        </div>
      </article>
    );
  }

  return (
    <div className={styles.page}>
      <Tabs
        ariaLabel="连接器视图"
        variant="segmented"
        value={subTab}
        onChange={setSubTab}
        items={[
          { key: "enabled", label: "已启用连接器", testId: "connector-subtab-enabled" },
          { key: "builtin", label: "内置连接器", testId: "connector-subtab-builtin" },
          { key: "custom", label: "自定义连接器", testId: "connector-subtab-custom" },
        ]}
      />

      {subTab === "enabled" ? (
        instancesQuery.isLoading && !instancesQuery.data ? (
          <Loading label="载入连接器…" />
        ) : instancesQuery.isError ? (
          <ErrorState
            message="连接器加载失败"
            onRetry={() => void instancesQuery.refetch()}
          />
        ) : instances.length === 0 ? (
          <div className={styles.emptyCard}>
            <span className={styles.emptyGlyph}>
              <Glyph name="plug" size={26} />
            </span>
            <b>还没有连接器</b>
            <p>Webhook 可投递事件，自定义 MCP 可发现并调用工具；GitHub/飞书支持 OAuth2 授权，邮箱支持 IMAP 探测与邮件读取。</p>
            <div className={styles.emptyActions}>
              <Button
                data-testid="connector-new"
                disabled={!canWrite}
                onClick={() => openCreate("webhook")}
              >
                添加连接器
              </Button>
              <Button variant="secondary" onClick={() => setSubTab("builtin")}>
                浏览内置连接器
              </Button>
            </div>
          </div>
        ) : (
          <div className={styles.grid}>
            {instances.map(renderEnabledCard)}
            <AddCard
              title="添加连接"
              hint="从内置连接器或 MCP 开始。"
              testId="connector-new"
              disabled={!canWrite}
              onClick={() => openCreate("webhook")}
            />
            <AddCard
              title="导入 OpenAPI"
              hint="从 URL 或 JSON 文档生成可调用工具。"
              testId="openapi-new"
              disabled={!canWrite}
              onClick={openOpenApiImport}
            />
          </div>
        )
      ) : null}

      {subTab === "builtin" ? (
        <section className={styles.section}>
          <div className={styles.chips}>
            {["全部", ...categories].map((name) => (
              <button
                key={name}
                type="button"
                className={`${styles.chip} ${category === name ? styles.chipOn : ""}`}
                onClick={() => setCategory(name)}
              >
                {name}
              </button>
            ))}
          </div>
          {catalogQuery.isLoading && !catalogQuery.data ? (
            <Loading label="载入内置连接器…" />
          ) : catalogQuery.isError ? (
            <ErrorState
              message="内置目录加载失败"
              onRetry={() => void catalogQuery.refetch()}
            />
          ) : (
            <div className={styles.grid}>
              {visibleCatalog.map((item) => {
                const meta = kindMeta(item.kind);
                const count = instances.filter((row) => row.kind === item.kind).length;
                const configured = count > 0;
                return (
                  <article
                    key={item.catalogId}
                    className={styles.card}
                    data-testid="connector-catalog-row"
                  >
                    <div className={styles.cardTop}>
                      <span
                        className={`${styles.avatar} ${AVATAR_TONE[meta.tone] ?? styles.avatarBlue}`}
                      >
                        {initials(item.name)}
                      </span>
                      <div className={styles.identity}>
                        <div className={styles.nameRow}>
                          <b>{item.name}</b>
                        </div>
                        <span className={styles.desc}>{item.note || meta.desc}</span>
                      </div>
                      <span
                        className={`${styles.tag} ${configured ? styles.tagGreen : styles.tagNeutral}`}
                      >
                        {configured ? "已添加" : "未配置"}
                      </span>
                    </div>
                    <div className={styles.metaRow}>
                      <span className={`${styles.tag} ${styles.tagOutline}`}>
                        {meta.category}
                      </span>
                      <span className={`${styles.tag} ${styles.tagNeutral}`}>
                        {credentialLabel(item.authKind)}
                      </span>
                      {item.executionSupported === false ? (
                        <span className={`${styles.tag} ${styles.tagAmber}`}>仅凭证</span>
                      ) : (
                        <span className={`${styles.tag} ${styles.tagGreen}`}>可执行工具</span>
                      )}
                    </div>
                    <div className={styles.foot}>
                      <Button
                        size="sm"
                        variant="outline"
                        disabled={!canWrite}
                        onClick={() => (
                          item.kind === "openapi"
                            ? openOpenApiImport()
                            : openCreate(item.kind)
                        )}
                      >
                        {item.kind === "openapi"
                          ? "导入"
                          : (configured ? "添加实例" : "连接")}
                      </Button>
                      <span className={styles.spacer} />
                      <span className={styles.hint}>
                        {item.executionSupported === false
                          ? (configured
                            ? `${count} 个实例 · 执行尚未接入`
                            : "仅保存凭证 · 执行尚未接入")
                          : (configured
                            ? `${count} 个实例 · 可调用工具`
                            : "可执行工具 · 创建后刷新工具")}
                      </span>
                    </div>
                  </article>
                );
              })}
            </div>
          )}
        </section>
      ) : null}

      {subTab === "custom" ? (
        <section className={styles.section}>
          <div className={styles.toolbar}>
            <div className={styles.chips}>
              <button
                type="button"
                className={`${styles.chip} ${mcpMode === "visual" ? styles.chipOn : ""}`}
                onClick={() => setMcpMode("visual")}
              >
                可视化
              </button>
              <button
                type="button"
                className={`${styles.chip} ${mcpMode === "json" ? styles.chipOn : ""}`}
                onClick={() => setMcpMode("json")}
              >
                {"</>"} JSON
              </button>
            </div>
            <span className={styles.spacer} />
            <Button
              size="sm"
              variant="outline"
              disabled={!canWrite}
              onClick={() => openCreate("mcp", "http")}
            >
              添加 HTTP Server
            </Button>
            <Button
              size="sm"
              variant="outline"
              disabled={!canWrite}
              onClick={() => openCreate("mcp", "stdio")}
            >
              添加 Stdio Server
            </Button>
          </div>

          {mcpMode === "visual" ? (
            instancesQuery.isLoading && !instancesQuery.data ? (
              <Loading label="载入自定义连接器…" />
            ) : (
              <div className={styles.grid}>
                {customInstances.map(renderCustomCard)}
                <AddCard
                  title="添加 MCP Server"
                  hint="支持 HTTP / Stdio、Headers、Args、Env。"
                  testId="mcp-add-card"
                  disabled={!canWrite}
                  onClick={() => openCreate("mcp", "http")}
                />
              </div>
            )
          ) : (
            <div className={styles.jsonPanel}>
              <div className={styles.jsonHead}>
                <b>MCP 配置 JSON</b>
                <span className={styles.hint}>
                  支持 {"{ \"servers\": { ... } }"} 或 name → server 简写；保存后可在实例里发现工具。
                </span>
              </div>
              <textarea
                data-testid="mcp-json-editor"
                value={jsonText}
                spellCheck={false}
                onChange={(event) => {
                  setJsonText(event.target.value);
                  setJsonError(null);
                }}
              />
              {jsonError ? (
                <p className={styles.jsonError} role="alert">
                  {jsonError}
                </p>
              ) : null}
              <div className={styles.jsonFoot}>
                <Button size="sm" variant="secondary" onClick={validateJson}>
                  校验格式
                </Button>
                <span className={styles.spacer} />
                <Button
                  size="sm"
                  data-testid="mcp-json-save"
                  disabled={!canWrite}
                  loading={create.isPending}
                  onClick={saveJson}
                >
                  保存 JSON
                </Button>
              </div>
            </div>
          )}
        </section>
      ) : null}

      <ConnectorDrawer
        open={drawer !== null}
        instance={drawer?.instance ?? null}
        initialKind={drawer?.kind ?? "webhook"}
        initialTransport={drawer?.transport}
        catalog={catalog}
        onClose={() => setDrawer(null)}
        onNotice={setNotice}
        onError={setError}
      />

      <Dialog
        open={openApiOpen}
        onOpenChange={(open) => {
          if (!open && !importOpenApi.isPending) setOpenApiOpen(false);
        }}
        title="导入 OpenAPI 工具"
        description="支持 OpenAPI 3.x / Swagger 2.0；GET 工具只读，写方法默认高风险需审批。鉴权凭证只写入加密配置，不会回显。"
        footer={
          <>
            <Button
              variant="secondary"
              disabled={importOpenApi.isPending}
              onClick={() => setOpenApiOpen(false)}
            >
              取消
            </Button>
            <Button
              data-testid="openapi-import-submit"
              loading={importOpenApi.isPending}
              onClick={() => void submitOpenApiImport()}
            >
              导入
            </Button>
          </>
        }
      >
        <div style={{ display: "grid", gap: 10 }}>
          <label>
            OpenAPI 文档 URL（JSON / YAML）
            <input
              data-testid="openapi-import-url"
              type="url"
              value={openApiUrl}
              placeholder="https://example.com/openapi.json"
              onChange={(event) => setOpenApiUrl(event.target.value)}
              style={{ width: "100%", marginTop: 4 }}
            />
          </label>
          <label>
            或粘贴内联文档（JSON）
            <textarea
              data-testid="openapi-import-spec"
              value={openApiSpec}
              spellCheck={false}
              placeholder='{"openapi":"3.0.3","info":...,"paths":...}'
              onChange={(event) => setOpenApiSpec(event.target.value)}
              style={{ width: "100%", minHeight: 110, marginTop: 4 }}
            />
          </label>
          <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 10 }}>
            <label>
              显示名称（可选）
              <input
                data-testid="openapi-import-name"
                value={openApiName}
                onChange={(event) => setOpenApiName(event.target.value)}
                style={{ width: "100%", marginTop: 4 }}
              />
            </label>
            <label>
              Base URL 覆盖（可选）
              <input
                data-testid="openapi-import-base-url"
                value={openApiBaseUrl}
                placeholder="https://api.example.com"
                onChange={(event) => setOpenApiBaseUrl(event.target.value)}
                style={{ width: "100%", marginTop: 4 }}
              />
            </label>
          </div>
          <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 10 }}>
            <label>
              鉴权方式
              <select
                data-testid="openapi-import-auth-type"
                value={openApiAuthType}
                onChange={(event) => setOpenApiAuthType(event.target.value)}
                style={{ width: "100%", marginTop: 4 }}
              >
                <option value="none">无鉴权</option>
                <option value="bearer">Bearer Token</option>
                <option value="apiKey">API Key</option>
                <option value="basic">Basic（用户名:密码）</option>
              </select>
            </label>
            {openApiAuthType !== "none" ? (
              <label>
                {openApiAuthType === "basic"
                  ? "用户名:密码"
                  : openApiAuthType === "apiKey" ? "API Key" : "Token"}
                <input
                  data-testid="openapi-import-token"
                  type="password"
                  value={openApiToken}
                  onChange={(event) => setOpenApiToken(event.target.value)}
                  style={{ width: "100%", marginTop: 4 }}
                />
              </label>
            ) : null}
          </div>
          {openApiAuthType === "apiKey" ? (
            <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 10 }}>
              <label>
                参数位置
                <select
                  value={openApiKeyLocation}
                  onChange={(event) => setOpenApiKeyLocation(
                    event.target.value === "query" ? "query" : "header",
                  )}
                  style={{ width: "100%", marginTop: 4 }}
                >
                  <option value="header">Header</option>
                  <option value="query">Query</option>
                </select>
              </label>
              <label>
                参数名
                <input
                  value={openApiKeyName}
                  onChange={(event) => setOpenApiKeyName(event.target.value)}
                  style={{ width: "100%", marginTop: 4 }}
                />
              </label>
            </div>
          ) : null}
          {canWrite && canAdmin ? (
            <label style={{ display: "flex", gap: 8, alignItems: "center" }}>
              <input
                type="checkbox"
                checked={openApiAllowPrivate}
                onChange={(event) => setOpenApiAllowPrivate(event.target.checked)}
              />
              允许私网 / 回环目标（仅管理员，慎用）
            </label>
          ) : null}
          {openApiError ? (
            <p role="alert" style={{ color: "var(--color-danger, #b42318)" }}>
              {openApiError}
            </p>
          ) : null}
        </div>
      </Dialog>

      <Dialog
        open={pendingDelete !== null}
        onOpenChange={(open) => {
          if (!open) setPendingDelete(null);
        }}
        title="删除连接器"
        description="删除后对话中不能再选择该实例；历史会话不受影响。"
        footer={
          <>
            <Button variant="secondary" onClick={() => setPendingDelete(null)}>
              取消
            </Button>
            <Button
              variant="danger"
              loading={remove.isPending}
              onClick={() => {
                if (!pendingDelete) return;
                remove.mutate(pendingDelete.instanceId, {
                  onSuccess: () => {
                    setNotice(`已删除 ${pendingDelete.displayName}`);
                    setPendingDelete(null);
                  },
                  onError: (err) => setError(messageOf(err)),
                });
              }}
            >
              确认删除
            </Button>
          </>
        }
      >
        <p>确定删除「{pendingDelete?.displayName}」？</p>
      </Dialog>
    </div>
  );
}
