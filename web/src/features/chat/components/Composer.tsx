import {
  useEffect,
  useRef,
  useState,
  type ChangeEvent,
  type KeyboardEvent,
} from "react";
import { Link } from "react-router";
import type {
  AgentRow,
  ConnectorInstanceRow,
  KnowledgeBaseRow,
  ModelRow,
  SubagentRow,
  WorkspaceEntry,
} from "@/lib/api/wire";
import { workspace } from "@/lib/api/endpoints";
import styles from "./Composer.module.css";

type MenuKey =
  | "plus"
  | "model"
  | "mode"
  | "kb"
  | "connector"
  | "subagent"
  | "expert"
  | "skills"
  | "approval"
  | "mention"
  | "slash"
  | null;

const TOOL_MENUS = new Set<MenuKey>([
  "model", "mode", "kb", "connector", "subagent", "expert", "skills", "approval",
]);

interface Attachment {
  name: string;
  /** Workspace-relative path returned by the upload endpoint. */
  path: string;
  size: number;
  contentType: string;
  /** Text files are also embedded so the model sees them without a tool call. */
  content?: string;
}

export interface ChatUsage {
  input: number;
  output: number;
  cached: number;
  costMicros: number;
}

export interface ComposerProps {
  disabled: boolean;
  status: string;
  restoredInput: string | null;
  onConsumedRestore: () => void;
  onSend: (content: string) => void;
  modelLabel: string;
  models: ModelRow[];
  modelValue: string;
  onModelChange: (model: string) => void;
  kbs: KnowledgeBaseRow[];
  kbIds: string[];
  onToggleKb: (kbId: string) => void;
  connectors: ConnectorInstanceRow[];
  connectorIds: string[];
  onToggleConnector: (instanceId: string) => void;
  experts: AgentRow[];
  subagents: SubagentRow[];
  subagentIds: string[];
  onToggleSubagent: (subagentId: string) => void;
  approvalPolicy: "ask" | "auto";
  onApprovalPolicyChange: (policy: "ask" | "auto") => void;
  mode: "act" | "ask" | "plan";
  onModeChange: (mode: "act" | "ask" | "plan") => void;
  /** Workspace files offered by the @ menu (first entries are enough). */
  mentionFiles?: WorkspaceEntry[];
  onNewThread: () => void;
  onExport: () => void;
  onNotice?: (message: string) => void;
  /** A turn is streaming: the send button becomes Stop, Enter queues. */
  streaming?: boolean;
  onStop?: () => void;
  queued?: string[];
  onQueue?: (content: string) => void;
  onRemoveQueued?: (index: number) => void;
  /** Token usage for the current thread (trace usage.recorded sum). */
  usage?: ChatUsage;
  /** Workspace scope for uploads: `user` or `agent:<id>`. */
  workspaceScope?: string;
}

const MAX_HEIGHT = 180;
const MAX_FILES = 5;
const MAX_FILE_BYTES = 10_000_000;
const TEXT_EMBED_BYTES = 200_000;

const TEXT_EXTENSIONS = /\.(md|markdown|txt|csv|tsv|json|ya?ml|xml|log|py|ts|tsx|js|jsx|css|html|sh)$/i;

function looksTextual(file: File): boolean {
  return file.type.startsWith("text/") || TEXT_EXTENSIONS.test(file.name);
}

function toBase64(bytes: Uint8Array): string {
  let binary = "";
  const chunk = 0x8000;
  for (let index = 0; index < bytes.length; index += chunk) {
    binary += String.fromCharCode(...bytes.subarray(index, index + chunk));
  }
  return btoa(binary);
}

const COMMANDS = [
  { name: "new", hint: "新建一个会话" },
  { name: "plan", hint: "先给出执行计划，再动手" },
  { name: "export", hint: "导出当前对话为 Markdown" },
  { name: "help", hint: "查看可用命令" },
];

function flattenFiles(
  items: WorkspaceEntry[], out: WorkspaceEntry[] = [],
): WorkspaceEntry[] {
  for (const item of items) {
    if (out.length >= 40) break;
    if (item.type === "file") out.push(item);
    else if (item.children?.length) flattenFiles(item.children, out);
  }
  return out;
}

/**
 * Prototype composer: card with chips row, attachment queue, toolbar menus
 * (mode/model/KB/connector/sub-agent/approval), `@` and `/` menus.
 *
 * Attachments are read in the browser and appended to the turn text — the
 * backend has no upload endpoint in v1.0, so this is honest text context,
 * not a fake file card.
 */
export function Composer({
  disabled, status, restoredInput, onConsumedRestore, onSend,
  modelLabel, models, modelValue, onModelChange,
  kbs, kbIds, onToggleKb,
  connectors, connectorIds, onToggleConnector,
  subagents, subagentIds, onToggleSubagent,
  experts,
  approvalPolicy, onApprovalPolicyChange,
  mode, onModeChange,
  mentionFiles = [], onNewThread, onExport, onNotice, streaming = false, onStop,
  queued = [], onQueue, onRemoveQueued, usage, workspaceScope = "user",
}: ComposerProps) {
  const [value, setValue] = useState("");
  const [attachments, setAttachments] = useState<Attachment[]>([]);
  const [menu, setMenu] = useState<MenuKey>(null);
  const [fileError, setFileError] = useState<string | null>(null);
  const [uploading, setUploading] = useState(0);
  const root = useRef<HTMLDivElement | null>(null);
  const ref = useRef<HTMLTextAreaElement | null>(null);
  const fileInput = useRef<HTMLInputElement | null>(null);

  // rollback restore lands in the box after mount (input is never swallowed)
  useEffect(() => {
    if (restoredInput === null) return;
    setValue((current) => (current === "" ? restoredInput : current));
    onConsumedRestore();
  }, [restoredInput, onConsumedRestore]);

  // autogrow: 2 rows minimum, capped so long drafts scroll instead of pushing
  useEffect(() => {
    const node = ref.current;
    if (!node) return;
    node.style.height = "auto";
    node.style.height = `${Math.min(node.scrollHeight, MAX_HEIGHT)}px`;
  }, [value]);

  // close menus on outside click / Escape
  useEffect(() => {
    if (!menu) return;
    function onDown(event: MouseEvent) {
      if (!root.current?.contains(event.target as Node)) setMenu(null);
    }
    function onKey(event: globalThis.KeyboardEvent) {
      if (event.key === "Escape") setMenu(null);
    }
    document.addEventListener("mousedown", onDown);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDown);
      document.removeEventListener("keydown", onKey);
    };
  }, [menu]);

  function insert(text: string) {
    const node = ref.current;
    if (!node) {
      setValue((current) => current + text);
      return;
    }
    const start = node.selectionStart ?? value.length;
    const end = node.selectionEnd ?? value.length;
    const next = value.slice(0, start) + text + value.slice(end);
    setValue(next);
    requestAnimationFrame(() => {
      node.focus();
      const caret = start + text.length;
      node.setSelectionRange(caret, caret);
    });
  }

  function submit() {
    const text = value.trim();
    if ((!text && attachments.length === 0) || disabled || uploading > 0) return;
    let content = text;
    for (const file of attachments) {
      content += `\n\n--- 附件：${file.name}（${file.path}）---\n`;
      content += file.content ?? "已上传到工作区；需要时用 fs.read 读取该路径。";
    }
    setValue("");
    setAttachments([]);
    setMenu(null);
    if (streaming && onQueue) {
      onQueue(content.trim());
    } else {
      onSend(content.trim());
    }
    ref.current?.focus();
  }

  function onKeyDown(event: KeyboardEvent<HTMLTextAreaElement>) {
    if (event.key === "Escape") {
      setMenu(null);
      return;
    }
    if (event.key === "Enter" && !event.shiftKey) {
      event.preventDefault();
      submit();
    }
  }

  function onChange(event: ChangeEvent<HTMLTextAreaElement>) {
    const next = event.target.value;
    setValue(next);
    // prototype: typing `/` or `@` at the end opens the respective menu
    if (next === "/") setMenu("slash");
    else if (next.endsWith("@")) setMenu("mention");
    else if (menu === "slash" || menu === "mention") setMenu(null);
  }

  async function addFiles(files: FileList | null) {
    if (!files?.length) return;
    const picked = Array.from(files).slice(0, MAX_FILES);
    const problems: string[] = [];
    setUploading((current) => current + picked.length);
    const loaded = await Promise.all(
      picked.map(async (file): Promise<Attachment | null> => {
        if (file.size > MAX_FILE_BYTES) {
          problems.push(`${file.name} 超过 10MB，未加入`);
          return null;
        }
        try {
          const bytes = new Uint8Array(await file.arrayBuffer());
          const uploaded = await workspace.upload(
            workspaceScope, file.name, toBase64(bytes), file.type || undefined,
          );
          let content: string | undefined;
          if (looksTextual(file) && file.size <= TEXT_EMBED_BYTES) {
            const text = await file.text();
            if (!text.includes("\u0000")) content = text;
          }
          return {
            name: uploaded.name,
            path: uploaded.path,
            size: uploaded.size,
            contentType: uploaded.contentType,
            content,
          } satisfies Attachment;
        } catch (error) {
          problems.push(
            `${file.name} 上传失败${error instanceof Error ? `：${error.message}` : ""}`,
          );
          return null;
        } finally {
          setUploading((current) => Math.max(0, current - 1));
        }
      }),
    );
    const good = loaded.filter((item): item is Attachment => item !== null);
    if (good.length) setAttachments((current) => [...current, ...good]);
    setFileError(problems.length ? problems.join("；") : null);
    if (fileInput.current) fileInput.current.value = "";
  }

  function runCommand(name: string) {
    setMenu(null);
    if (name === "new") {
      onNewThread();
      return;
    }
    if (name === "export") {
      onExport();
      return;
    }
    if (name === "plan") {
      onModeChange("plan");
      onNotice?.("已切换到 Plan 模式：先出计划，不执行工具。");
      return;
    }
    onNotice?.(
      "可用命令：/new 新建、/plan 先出计划、/export 导出；输入 @ 可引用专家、知识库或文件。",
    );
  }

  const files = flattenFiles(mentionFiles);
  const modelText = modelValue || modelLabel || "默认模型";
  const modeText = mode === "ask" ? "Ask" : mode === "plan" ? "Plan" : "Act";
  const busy = disabled;

  const toolRows: Array<[MenuKey, string, string, string]> = [
    ["mode", "✦", "对话模式", modeText],
    ["model", "⚙", "模型", modelText],
    ["connector", "⇄", "连接器", connectorIds.length ? `${connectorIds.length} 个` : "关"],
    ["kb", "◇", "知识库", kbIds.length ? `${kbIds.length} 个` : "关"],
    ["skills", "✧", "技能", "按专家"],
    ["expert", "◉", "专家", `${experts.length} 位`],
    ["subagent", "◈", "子智能体", subagentIds.length ? `${subagentIds.length} 个` : "关"],
    ["approval", "✓", "审批策略", approvalPolicy === "auto" ? "全允许" : "每次"],
  ];
  const showToolMenu = menu === "plus" || TOOL_MENUS.has(menu);

  const hasUsage = Boolean(usage && (usage.input > 0 || usage.output > 0));

  return (
    <div className={styles.wrap} ref={root}>
      {hasUsage && usage ? (
        <div className={styles.usageBar} data-testid="chat-usage">
          <span className={styles.usageMain}>
            本次对话 <b>{usage.input.toLocaleString()}</b> 输入 /{" "}
            <b>{usage.output.toLocaleString()}</b> 输出
            {usage.cached > 0 ? <i>缓存 {usage.cached.toLocaleString()}</i> : null}
          </span>
          <span className={styles.spacer} />
          {usage.costMicros > 0 ? (
            <span className={styles.usageCost}>
              ¥{(usage.costMicros / 1_000_000).toFixed(4)}
            </span>
          ) : null}
        </div>
      ) : null}
      {queued.length ? (
        <div className={styles.queueRow} data-testid="composer-queue">
          <span className={styles.queueLabel}>队列 {queued.length}</span>
          {queued.map((item, index) => (
            <span key={`${item}-${index}`} className={styles.queueChip}>
              {item.length > 32 ? `${item.slice(0, 32)}…` : item}
              <button
                type="button"
                aria-label={`撤回队列消息 ${index + 1}`}
                onClick={() => onRemoveQueued?.(index)}
              >
                ×
              </button>
            </span>
          ))}
        </div>
      ) : null}
      {attachments.length ? (
        <div className={styles.attachRow}>
          {attachments.map((file, index) => (
            <span
              key={`${file.name}-${index}`}
              className={styles.attachChip}
              title={file.path}
            >
              <span aria-hidden="true">▤</span> {file.name}
              <button
                type="button"
                aria-label={`移除附件 ${file.name}`}
                onClick={() => {
                  const removed = attachments[index];
                  setAttachments((current) => current.filter((_, i) => i !== index));
                  if (removed?.path) {
                    void workspace.deleteUpload(workspaceScope, removed.path).catch(() => {
                      /* best-effort cleanup; the workspace still hides it */
                    });
                  }
                }}
              >
                ×
              </button>
            </span>
          ))}
        </div>
      ) : null}
      {uploading > 0 ? (
        <p className={styles.fileError}>正在上传 {uploading} 个附件…</p>
      ) : null}
      {fileError ? <p className={styles.fileError}>{fileError}</p> : null}

      <div className={styles.composer}>
        {menu ? (
          <div
            className={`${styles.popover} ${
              showToolMenu ? styles.toolPopover : ""
            }`}
            role="dialog"
            aria-label="输入选项"
          >
            {showToolMenu ? (
              <div className={styles.toolShell}>
                <div className={styles.toolNav}>
                  <div className={styles.menuTitle}>更多工具</div>
                  {toolRows.map(([key, icon, label, value]) => {
                    const testId = key === "connector"
                      ? "composer-connectors"
                      : key === "subagent"
                        ? "composer-subagents"
                        : `composer-${key}`;
                    return (
                      <button
                        key={key}
                        type="button"
                        className={`${styles.toolRow} ${
                          menu === key ? styles.toolRowOn : ""
                        }`}
                        data-testid={testId}
                        onClick={() => setMenu(key)}
                      >
                        <span className={styles.toolRowIcon} aria-hidden="true">
                          {icon}
                        </span>
                        <span className={styles.toolRowLabel}>{label}</span>
                        <span className={styles.toolRowMeta}>{value}</span>
                        <span className={styles.toolRowChev} aria-hidden="true">›</span>
                      </button>
                    );
                  })}
                </div>
                <div className={styles.toolDetail}>
                  {menu === "plus" ? (
                    <p className={styles.toolHint}>
                      选择左侧工具，配置本会话的模式、模型或上下文。
                    </p>
                  ) : null}

            {menu === "mode" ? (
              <div className={styles.menuList}>
                <div className={styles.menuTitle}>运行模式（本会话）</div>
                {([
                  ["act", "Act", "直接执行；写操作仍按策略审批"],
                  ["ask", "Ask", "先澄清问题，不执行工具"],
                  ["plan", "Plan", "只输出计划，不执行工具"],
                ] as const).map(([key, label, hint]) => (
                  <button
                    key={key}
                    type="button"
                    className={`${styles.menuItem} ${mode === key ? styles.menuItemOn : ""}`}
                    data-testid={`composer-mode-${key}`}
                    onClick={() => {
                      onModeChange(key);
                      setMenu(null);
                    }}
                  >
                    <span>{label}</span>
                    <span className={styles.menuMeta}>{hint}</span>
                  </button>
                ))}
              </div>
            ) : null}

            {menu === "model" ? (
              <div className={styles.menuList}>
                <div className={styles.menuTitle}>选择模型（本会话）</div>
                {models.length === 0 ? (
                  <p className={styles.menuEmpty}>
                    还没有可用模型，当前使用 FakeModel 模拟输出（仅开发/测试）；请在「管理 → 模型配置」接入提供商。
                  </p>
                ) : (
                  models.map((model) => (
                    <button
                      key={model.modelId}
                      type="button"
                      className={`${styles.menuItem} ${modelValue === model.name ? styles.menuItemOn : ""}`}
                      onClick={() => {
                        onModelChange(model.name);
                        setMenu(null);
                      }}
                    >
                      <span>{model.name}</span>
                      <span className={styles.menuMeta}>{model.provider}</span>
                    </button>
                  ))
                )}
                {modelValue ? (
                  <button
                    type="button"
                    className={styles.menuClear}
                    onClick={() => {
                      onModelChange("");
                      setMenu(null);
                    }}
                  >
                    恢复默认模型
                  </button>
                ) : null}
                <Link className={styles.menuClear} to="/admin?tab=models">
                  管理模型
                </Link>
              </div>
            ) : null}

            {menu === "kb" ? (
              <div className={styles.menuList}>
                <div className={styles.menuTitle}>知识库（可多选）</div>
                {kbs.length === 0 ? (
                  <p className={styles.menuEmpty}>
                    还没有知识库。到「知识」页创建并上传文档后即可在这里启用。
                  </p>
                ) : (
                  kbs.map((kb) => (
                    <label key={kb.kbId} className={styles.checkRow}>
                      <input
                        type="checkbox"
                        checked={kbIds.includes(kb.kbId)}
                        onChange={() => onToggleKb(kb.kbId)}
                      />
                      <span className={styles.checkName}>{kb.name}</span>
                      <span className={styles.menuMeta}>{kb.docCount} 文档</span>
                    </label>
                  ))
                )}
                {kbIds.length ? (
                  <button
                    type="button"
                    className={styles.menuClear}
                    onClick={() => kbIds.forEach((id) => onToggleKb(id))}
                  >
                    全部关闭
                  </button>
                ) : null}
                <p className={styles.menuHint}>
                  启用的库会在每轮对话前检索，并把命中的片段作为依据交给模型。
                </p>
                <Link className={styles.menuClear} to="/knowledge">管理知识库</Link>
              </div>
            ) : null}

            {menu === "connector" ? (
              <div className={styles.menuList}>
                <div className={styles.menuTitle}>连接器（可多选）</div>
                {connectors.length === 0 ? (
                  <p className={styles.menuEmpty}>
                    还没有连接器实例。到「连接」页添加 MCP 或内置连接器。
                  </p>
                ) : (
                  connectors.map((connector) => (
                    <label key={connector.instanceId} className={styles.checkRow}>
                      <input
                        type="checkbox"
                        checked={connectorIds.includes(connector.instanceId)}
                        onChange={() => onToggleConnector(connector.instanceId)}
                      />
                      <span className={styles.checkName}>{connector.displayName}</span>
                      <span className={styles.menuMeta}>
                        {connector.status === "authorized" || connector.configured
                          ? "已连接"
                          : "待配置"}
                      </span>
                    </label>
                  ))
                )}
                <p className={styles.menuHint}>
                  选择会记录在本会话；连接器工具的执行委派在 v1.1 接入。
                </p>
                <Link className={styles.menuClear} to="/connections">管理连接器</Link>
              </div>
            ) : null}

            {menu === "subagent" ? (
              <div className={styles.menuList}>
                <div className={styles.menuTitle}>子智能体（可多选）</div>
                {subagents.length === 0 ? (
                  <p className={styles.menuEmpty}>
                    当前专家还没有子智能体。到「个性化 → 子智能体」新建或从分类安装。
                  </p>
                ) : (
                  subagents.map((subagent) => (
                    <label
                      key={subagent.subagentId}
                      className={styles.checkRow}
                    >
                      <input
                        type="checkbox"
                        data-testid="subagent-option"
                        checked={subagentIds.includes(subagent.subagentId)}
                        onChange={() => onToggleSubagent(subagent.subagentId)}
                      />
                      <span className={styles.checkName}>
                        {subagent.emoji ? `${subagent.emoji} ` : ""}
                        {subagent.name}
                      </span>
                      <span className={styles.menuMeta}>
                        {subagent.model || "默认模型"}
                      </span>
                    </label>
                  ))
                )}
                <p className={styles.menuHint}>
                  选中的子智能体可读取工作区文件；写文件需要审批，不能再次委派。
                </p>
                <Link
                  className={styles.menuClear}
                  to="/personalization?tab=subagents"
                >
                  管理子智能体
                </Link>
              </div>
            ) : null}

            {menu === "expert" ? (
              <div className={styles.menuList}>
                <div className={styles.menuTitle}>专家</div>
                {experts.length === 0 ? (
                  <p className={styles.menuEmpty}>
                    暂无可用专家；先在「专家」页创建或发布。
                  </p>
                ) : (
                  experts.map((agent) => (
                    <button
                      key={agent.agentId}
                      type="button"
                      className={styles.menuItem}
                      data-testid="composer-expert-option"
                      onClick={() => {
                        insert(`@${agent.name} `);
                        setMenu(null);
                      }}
                    >
                      <span>◉ {agent.name}</span>
                      <span className={styles.menuMeta}>插入提及</span>
                    </button>
                  ))
                )}
                <Link className={styles.menuClear} to="/agents">管理专家</Link>
              </div>
            ) : null}

            {menu === "skills" ? (
              <div className={styles.menuList}>
                <div className={styles.menuTitle}>技能</div>
                <p className={styles.menuHint}>
                  技能由专家装配，不能在单个会话里单独启停。
                  到「个性化 → 技能」调整后，新消息立即使用新装配。
                </p>
                <Link className={styles.menuClear} to="/personalization?tab=skills">
                  打开技能设置
                </Link>
              </div>
            ) : null}

            {menu === "approval" ? (
              <div className={styles.menuList}>
                <div className={styles.menuTitle}>工具审批策略（本会话）</div>
                <button
                  type="button"
                  className={`${styles.menuItem} ${approvalPolicy === "ask" ? styles.menuItemOn : ""}`}
                  onClick={() => {
                    onApprovalPolicyChange("ask");
                    setMenu(null);
                  }}
                >
                  <span>每次询问</span>
                  <span className={styles.menuMeta}>写操作弹审批卡</span>
                </button>
                <button
                  type="button"
                  className={`${styles.menuItem} ${approvalPolicy === "auto" ? styles.menuItemOn : ""}`}
                  onClick={() => {
                    onApprovalPolicyChange("auto");
                    setMenu(null);
                  }}
                >
                  <span>本会话全允许</span>
                  <span className={styles.menuMeta}>仅升级 ask，deny 仍生效</span>
                </button>
                <p className={styles.menuHint}>
                  全允许不会绕过策略拒绝（critical、未授权插件、禁用工具）。
                </p>
              </div>
            ) : null}
                </div>
              </div>
            ) : null}

            {menu === "slash" ? (
              <div className={styles.menuList}>
                <div className={styles.menuTitle}>命令</div>
                {COMMANDS.map((command) => (
                  <button
                    key={command.name}
                    type="button"
                    className={styles.menuItem}
                    onClick={() => runCommand(command.name)}
                  >
                    <span>/{command.name}</span>
                    <span className={styles.menuMeta}>{command.hint}</span>
                  </button>
                ))}
              </div>
            ) : null}

            {menu === "mention" ? (
              <div className={styles.menuList}>
                <div className={styles.menuTitle}>引用</div>
                {experts.length ? (
                  <div className={styles.menuSection}>专家</div>
                ) : null}
                {experts.map((agent) => (
                  <button
                    key={agent.agentId}
                    type="button"
                    className={styles.menuItem}
                    onClick={() => {
                      insert(`@${agent.name} `);
                      setMenu(null);
                    }}
                  >
                    <span>◈ {agent.name}</span>
                    <span className={styles.menuMeta}>专家</span>
                  </button>
                ))}
                {kbs.length ? <div className={styles.menuSection}>知识库</div> : null}
                {kbs.map((kb) => (
                  <button
                    key={kb.kbId}
                    type="button"
                    className={styles.menuItem}
                    onClick={() => {
                      insert(`@${kb.name} `);
                      setMenu(null);
                    }}
                  >
                    <span>◇ {kb.name}</span>
                    <span className={styles.menuMeta}>{kb.docCount} 文档</span>
                  </button>
                ))}
                {files.length ? (
                  <div className={styles.menuSection}>工作区文件</div>
                ) : null}
                {files.map((file) => (
                  <button
                    key={file.path}
                    type="button"
                    className={styles.menuItem}
                    onClick={() => {
                      insert(`@${file.path} `);
                      setMenu(null);
                    }}
                  >
                    <span>▤ {file.name}</span>
                    <span className={styles.menuMeta}>{file.path}</span>
                  </button>
                ))}
                {!experts.length && !kbs.length && !files.length ? (
                  <p className={styles.menuEmpty}>
                    暂无可引用项：发布专家、创建知识库或往工作区放文件后再试。
                  </p>
                ) : null}
              </div>
            ) : null}
          </div>
        ) : null}

        <textarea
          ref={ref}
          className={styles.input}
          rows={1}
          placeholder={streaming ? "回复生成中；Enter 加入队列…" : "回复，或输入 / 命令、@ 文件…"}
          value={value}
          onChange={onChange}
          onKeyDown={onKeyDown}
          aria-label="消息输入框"
          disabled={disabled && status !== "waiting_approval"}
        />

        <div className={styles.toolbar}>
          <button
            type="button"
            className={styles.iconBtn}
            title="更多工具：对话模式、模型、连接器、知识库、技能、专家、子智能体、审批"
            aria-label="更多工具"
            data-testid="composer-plus"
            onClick={() => setMenu(
              menu && (menu === "plus" || TOOL_MENUS.has(menu)) ? null : "plus",
            )}
          >
            <svg viewBox="0 0 24 24" aria-hidden="true">
              <path d="M3 3h7v7H3zM14 3h7v7h-7zM14 14h7v7h-7zM3 14h7v7H3z" />
            </svg>
          </button>
          <button
            type="button"
            className={styles.iconBtn}
            title="添加附件（≤10MB；文本内联，其他上传到工作区）"
            aria-label="添加附件"
            data-testid="composer-attach"
            onClick={() => fileInput.current?.click()}
          >
            <svg viewBox="0 0 24 24" aria-hidden="true">
              <path d="M12 5v14M5 12h14" />
            </svg>
          </button>
          <button
            type="button"
            className={styles.iconBtn}
            title="提及专家、知识库或文件"
            aria-label="提及"
            onClick={() => {
              setMenu(menu === "mention" ? null : "mention");
              if (value.endsWith("@")) setValue(value.slice(0, -1));
            }}
          >
            @
          </button>
          <button
            type="button"
            className={styles.iconBtn}
            title="命令"
            aria-label="命令"
            onClick={() => setMenu(menu === "slash" ? null : "slash")}
          >
            <svg viewBox="0 0 24 24" aria-hidden="true">
              <path d="M4 17l6-6-6-6M12 19h8" />
            </svg>
          </button>

          <div className={styles.right}>
            {streaming ? (
              <button
                type="button"
                className={`${styles.send} ${styles.stop}`}
                onClick={onStop}
                aria-label="停止生成"
                data-testid="composer-stop"
                title="停止生成"
              >
                ■
              </button>
            ) : (
              <button
                type="button"
                className={styles.send}
                onClick={submit}
                disabled={busy || uploading > 0 || (!value.trim() && attachments.length === 0)}
                aria-label="发送"
              >
                <svg viewBox="0 0 24 24" aria-hidden="true">
                  <path d="M22 2 11 13M22 2l-7 20-4-9-9-4 20-7z" />
                </svg>
              </button>
            )}
          </div>
        </div>
      </div>

      <input
        ref={fileInput}
        type="file"
        multiple
        hidden
        accept=".md,.markdown,.txt,.csv,.json,.log,.ts,.tsx,.js,.py,.sql,.yaml,.yml"
        data-testid="composer-file"
        onChange={(event) => void addFiles(event.target.files)}
      />
    </div>
  );
}
