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
  AttachmentInfo,
  ConnectorInstanceRow,
  KnowledgeBaseRow,
  ModelRow,
  SlashCommand,
  SubagentRow,
  TextAssistRequest,
  WorkspaceEntry,
} from "@/lib/api/wire";
import { attachments as attachmentsApi } from "@/lib/api/endpoints";
import { useChatT } from "@/lib/chatI18n";
import {
  contextHot,
  contextPercent,
  formatContextTokens,
  type ContextUsageLike,
} from "@/features/chat/context-usage";
import styles from "./Composer.module.css";

type MenuKey =
  | "plus"
  | "model"
  | "permission"
  | "kb"
  | "connector"
  | "subagent"
  | "expert"
  | "skills"
  | "mention"
  | "slash"
  | null;

const TOOL_MENUS = new Set<MenuKey>([
  "kb", "connector", "subagent", "expert", "skills",
]);

export type PermissionMode = "read" | "workspace" | "full";

const PERMISSION_OPTIONS: ReadonlyArray<[PermissionMode, string, string]> = [
  ["read", "仅可查看", "只能读取文件、检索资料，不能修改或执行写操作"],
  ["workspace", "工作区内修改", "可读写工作区；写操作仍会先让你确认"],
  ["full", "完全权限", "自动执行和放行常规审批，但明确的安全拒绝仍生效"],
];

interface Attachment {
  id: string;
  name: string;
  size: number;
  mime: string;
  url?: string;
  workspaceError?: string;
  reportError?: string;
  workspacePath?: string;
  reportId?: string;
  reportStatus?: string;
  reportRunId?: string;
  reportModel?: string;
  reportProvider?: string;
}

export type ComposerQueuedItem =
  | string
  | { key?: string; text: string; status?: string };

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
  onSend: (content: string, attachmentIds?: string[]) => void;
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
  /** Explicitly disable every connector for this session (`connectorIds=[]`). */
  onClearConnectors?: () => void;
  experts: AgentRow[];
  subagents: SubagentRow[];
  subagentIds: string[];
  onToggleSubagent: (subagentId: string) => void;
  permissionMode: PermissionMode;
  onPermissionChange: (mode: PermissionMode) => void;
  onModeChange: (mode: "act" | "ask" | "plan") => void;
  /** Workspace files offered by the @ menu (first entries are enough). */
  mentionFiles?: WorkspaceEntry[];
  onNewThread: () => void;
  onExport: () => void;
  /** /compact: manually compact the current thread's older context. */
  onCompact?: () => void;
  onNotice?: (message: string) => void;
  /** A turn is streaming: the send button becomes Stop, Enter queues. */
  streaming?: boolean;
  onStop?: () => void;
  queued?: ComposerQueuedItem[];
  onQueue?: (content: string, attachmentIds?: string[]) => void;
  onRemoveQueued?: (index: number) => void;
  /** Active thread id: lets uploads bind to the conversation ACL. */
  threadId?: string | null;
  /** Server-configured per-file upload limit (MiB); null means unknown. */
  maxUploadMb?: number | null;
  /** Token usage for the current thread (trace usage.recorded sum). */
  usage?: ChatUsage;
  /** Number of conversation rounds shown in the status popover. */
  roundCount?: number;
  /** Live context-window usage for the bottom status strip. */
  contextUsage?: ContextUsageLike | null;
  /** Open the context budget dialog; omit when no thread is open. */
  onOpenContext?: () => void;
  /** Workspace scope for uploads: `user` or `agent:<id>`. */
  workspaceScope?: string;
  /** Notify parent after a chat attachment is uploaded (refresh workspace tree). */
  onAttachmentUploaded?: () => void;
  /** Slash command registry from GET /slash/commands (G-CHAT-01). */
  slashCommands?: SlashCommand[];
  slashCommandsLoading?: boolean;
  /** Rewrite the draft through POST /text-assist; resolves to the new text. */
  onTextAssist?: (text: string, action: TextAssistAction) => Promise<string>;
}

export type TextAssistAction = NonNullable<TextAssistRequest["action"]>;

const MAX_HEIGHT = 180;
const MAX_FILES = 5;

const ASSIST_ACTIONS: ReadonlyArray<[TextAssistAction, string, string]> = [
  ["polish", "润色", "润色当前输入"],
  ["shorten", "精简", "精简当前输入"],
  ["expand", "展开", "补充当前输入"],
  ["formal", "正式", "改成更正式的表达"],
  ["casual", "口语", "改成更口语的表达"],
];

const CONTEXT_SEGMENT_LABELS: Record<string, string> = {
  system: "系统提示",
  tools: "工具定义",
  skills: "技能索引",
  memory: "记忆召回",
  knowledge: "知识依据",
  summary: "历史摘要",
  recent: "最近消息",
  output: "输出预留",
};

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
 * (permission/model/KB/connector/sub-agent), `@` and `/` menus.
 *
 * Attachments are read in the browser and appended to the turn text — the
 * backend has no upload endpoint in v1.0, so this is honest text context,
 * not a fake file card.
 */
export function Composer({
  disabled, status, restoredInput, onConsumedRestore, onSend,
  modelLabel, models, modelValue, onModelChange,
  kbs, kbIds, onToggleKb,
  connectors, connectorIds, onToggleConnector, onClearConnectors,
  subagents, subagentIds, onToggleSubagent,
  experts,
  permissionMode, onPermissionChange, onModeChange,
  mentionFiles = [], onNewThread, onExport, onCompact, onNotice, streaming = false, onStop,
  queued = [], onQueue, onRemoveQueued, usage, threadId = null, maxUploadMb = null,
  roundCount = 0, contextUsage = null, onOpenContext,
  slashCommands, slashCommandsLoading = false, onTextAssist,
  workspaceScope = "user", onAttachmentUploaded,
}: ComposerProps) {
  const ct = useChatT();
  const [value, setValue] = useState("");
  const [attachments, setAttachments] = useState<Attachment[]>([]);
  const [menu, setMenu] = useState<MenuKey>(null);
  const [fileError, setFileError] = useState<string | null>(null);
  const [assisting, setAssisting] = useState<TextAssistAction | null>(null);
  const [assistError, setAssistError] = useState<string | null>(null);
  const [uploading, setUploading] = useState(0);
  const [modelFilter, setModelFilter] = useState("");
  const [statusPopoverOpen, setStatusPopoverOpen] = useState(false);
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
    const hasReport = attachments.some((file) => Boolean(file.reportId));
    // Uploading a flood report with no typed instruction is still an intent
    // to extract it. Give the agent an explicit request instead of an empty
    // user message, so it can choose the report tools from the normal turn.
    const text = value.trim()
      || (hasReport ? ct("请提取这份洪评报告并输出结果。") : "");
    if ((!text && attachments.length === 0) || disabled || uploading > 0) return;
    const ids = attachments.map((file) => file.id).filter(Boolean);
    setValue("");
    setAttachments([]);
    setMenu(null);
    if (streaming && onQueue) {
      if (ids.length) onQueue(text, ids);
      else onQueue(text);
    } else if (ids.length) {
      onSend(text, ids);
    } else {
      onSend(text);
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

  const reportStatusText = (status: string) => {
    const labels: Record<string, string> = {
      pending: "等待中",
      queued: "排队中",
      running: "解析中",
      completed: "已完成",
      failed: "失败",
      cancelled: "已取消",
    };
    return status ? ct(labels[status] ?? status) : ct("未开始");
  };

  async function addFiles(files: FileList | null) {
    if (!files?.length) return;
    const room = Math.max(0, MAX_FILES - attachments.length);
    const picked = Array.from(files).slice(0, room);
    if (!picked.length) {
      setFileError(ct("最多添加 {n} 个附件", { n: MAX_FILES }));
      return;
    }
    const problems: string[] = [];
    let reportDetected = false;
    let deduplicated = false;
    const reportItems: Array<{
      status: string;
      runId: string;
      reportId: string;
    }> = [];
    const maxMb = maxUploadMb ?? 0;
    const maxBytes = maxMb * 1024 * 1024;
    setUploading((current) => current + picked.length);
    const loaded = await Promise.all(
      picked.map(async (file): Promise<Attachment | null> => {
        if (maxBytes > 0 && file.size > maxBytes) {
          problems.push(ct("{name} 超过 {mb}MB，未加入", {
            name: file.name,
            mb: maxMb,
          }));
          return null;
        }
        try {
          // Upload only stores/detects and mirrors the file. The agent decides
          // from the user's message whether to call report.extract/report.result.
          const uploaded = await attachmentsApi.upload(
            file, threadId, workspaceScope,
          );
          if (uploaded.reportId) {
            reportDetected = true;
            reportItems.push({
              status: uploaded.reportStatus ?? "",
              runId: uploaded.reportRunId ?? "",
              reportId: uploaded.reportId,
            });
          }
          if (uploaded.deduplicated) deduplicated = true;
          return {
            id: uploaded.id,
            name: uploaded.name,
            size: uploaded.size,
            mime: uploaded.mime,
            url: uploaded.url,
            workspaceError: uploaded.workspaceError ?? undefined,
            reportError: uploaded.reportError ?? undefined,
            workspacePath: uploaded.workspacePath ?? undefined,
            reportId: uploaded.reportId ?? undefined,
            reportStatus: uploaded.reportStatus ?? undefined,
            reportRunId: uploaded.reportRunId ?? undefined,
            reportModel: uploaded.reportModel ?? undefined,
            reportProvider: uploaded.reportProvider ?? undefined,
          } satisfies Attachment;
        } catch (error) {
          problems.push(
            ct("{name} 上传失败", { name: file.name })
            + (error instanceof Error ? `: ${error.message}` : ""),
          );
          return null;
        } finally {
          setUploading((current) => Math.max(0, current - 1));
        }
      }),
    );
    const good = loaded.filter((item): item is Attachment => item !== null);
    if (good.length) {
      setAttachments((current) => [...current, ...good]);
      onAttachmentUploaded?.();
    }
    if (reportDetected) {
      const existing = reportItems.find((item) => item.runId);
      if (existing) {
        onNotice?.(ct(
          "检测到洪评报告；已有解析任务（{status}），发送后会按你的指令复用或查询结果。",
          { status: reportStatusText(existing.status) },
        ));
      } else if (permissionMode !== "read") {
        onNotice?.(ct(
          "已识别洪评报告并保存；发送后会根据你的指令自动决定是否调用提取工具并输出结果。",
        ));
      } else {
        onNotice?.(ct(
          "已识别洪评报告并保存；当前是仅可查看权限，不会执行提取。切到工作区内修改或完全权限后发送提取指令即可。",
        ));
      }
    } else if (deduplicated) {
      onNotice?.(ct("检测到重复上传，已复用已有附件。"));
    }
    setFileError(problems.length ? problems.join("；") : null);
    if (fileInput.current) fileInput.current.value = "";
  }

  async function retryAttachment(index: number) {
    const file = attachments[index];
    if (!file) return;
    setUploading((current) => current + 1);
    try {
      const retried = await attachmentsApi.retry(file.id, {
        threadId,
        scope: workspaceScope,
      }) as unknown as AttachmentInfo;
      setAttachments((current) => current.map((item, itemIndex) => (
        itemIndex === index ? {
          ...item,
          workspaceError: retried.workspaceError ?? undefined,
          reportError: retried.reportError ?? undefined,
          workspacePath: retried.workspacePath ?? undefined,
          reportId: retried.reportId ?? undefined,
          reportStatus: retried.reportStatus ?? undefined,
          reportRunId: retried.reportRunId ?? undefined,
          reportModel: retried.reportModel ?? undefined,
          reportProvider: retried.reportProvider ?? undefined,
        } : item
      )));
      if (retried.workspaceError || retried.reportError) {
        onNotice?.(ct("重试后仍有错误，请查看附件提示。"));
      } else {
        onNotice?.(ct("附件同步已重试成功。"));
        onAttachmentUploaded?.();
      }
    } catch (error) {
      setFileError(
        ct("重试失败")
        + (error instanceof Error ? `: ${error.message}` : ""),
      );
    } finally {
      setUploading((current) => Math.max(0, current - 1));
    }
  }

  const commands = slashCommands ?? [];

  function runCommand(command: SlashCommand) {
    setMenu(null);
    if (command.action === "new_thread") {
      onNewThread();
      return;
    }
    if (command.action === "compact") {
      if (onCompact) onCompact();
      else onNotice?.(command.description);
      return;
    }
    if (command.action === "export") {
      onExport();
      return;
    }
    if (command.action === "set_mode" && command.mode) {
      onModeChange(command.mode);
      const label = command.mode === "plan"
        ? "Plan"
        : command.mode === "ask" ? "Ask" : "Act";
      onNotice?.(ct("已切换到 {label} 模式：{description}。", {
        label, description: command.description,
      }));
      return;
    }
    if (command.action === "help") {
      const list = commands
        .map((item) => `${item.usage} ${item.title}`)
        .join("、");
      onNotice?.(
        list
          ? ct("可用命令：{list}。输入 @ 可引用专家、知识库或文件。", { list })
          : command.description,
      );
      return;
    }
    onNotice?.(command.description);
  }

  async function applyAssist(action: TextAssistAction) {
    if (!onTextAssist) return;
    const source = value;
    const trimmed = source.trim();
    if (!trimmed) return;
    setAssisting(action);
    setAssistError(null);
    try {
      const next = await onTextAssist(trimmed, action);
      if (next) setValue((current) => (current === source ? next : current));
    } catch (error) {
      setAssistError(ct("文本处理失败：{error}", {
        error: error instanceof Error ? error.message : ct("请稍后重试"),
      }));
    } finally {
      setAssisting(null);
    }
  }

  const files = flattenFiles(mentionFiles);
  const modelText = modelValue || modelLabel || ct("默认模型");
  const busy = disabled;

  const toolRows: Array<[MenuKey, string, string, string]> = [
    ["connector", "⇄", ct("连接器"), connectorIds.length
      ? ct("{n} 个", { n: connectorIds.length }) : ct("关")],
    ["kb", "◇", ct("知识库"), kbIds.length
      ? ct("{n} 个", { n: kbIds.length }) : ct("关")],
    ["skills", "✧", ct("技能"), ct("按专家")],
    ["expert", "◉", ct("专家"), ct("{n} 位", { n: experts.length })],
    ["subagent", "◈", ct("子智能体"), subagentIds.length
      ? ct("{n} 个", { n: subagentIds.length }) : ct("关")],
  ];
  const showToolMenu = menu === "plus" || TOOL_MENUS.has(menu);
  const directMenu = menu === "permission" || menu === "model";
  const permissionLabel = PERMISSION_OPTIONS.find(
    ([key]) => key === permissionMode,
  )?.[1] ?? PERMISSION_OPTIONS[1][1];
  const filteredModels = modelFilter.trim()
    ? models.filter((model) => (
      `${model.name} ${model.provider} ${model.modelId}`
        .toLowerCase()
        .includes(modelFilter.trim().toLowerCase())
    ))
    : models;

  const hasUsage = Boolean(usage && (usage.input > 0 || usage.output > 0));
  const contextPct = contextPercent(contextUsage);
  const contextIsHot = contextHot(contextPct);
  const contextEstimated = contextUsage?.estimated === true;
  const contextHasWindow = Boolean(contextUsage && contextUsage.window > 0);
  const contextHasUsage = Boolean(contextUsage && contextUsage.used > 0);
  const contextValue = contextUsage
    ? contextHasWindow
      ? `${contextEstimated ? "≈" : ""}${contextPct}%`
      : contextHasUsage
        ? `${formatContextTokens(contextUsage.used)} tok`
        : "—"
    : "—";
  const contextTitle = contextUsage
    ? contextHasWindow
      ? ct(contextEstimated
        ? "估算上下文用量 {pct}%：{used} / {window} tokens"
        : "上下文用量 {pct}%：{used} / {window} tokens", {
        pct: contextPct,
        used: contextUsage.used.toLocaleString(),
        window: contextUsage.window.toLocaleString(),
      }) + ` · ${ct("点击查看上下文构成与压缩")}`
      : contextHasUsage
        ? ct("已用 {used} tokens · 当前模型未配置上下文窗口") + ` · ${ct("点击查看上下文构成与压缩")}`
        : ct("上下文预算尚未统计") + ` · ${ct("点击查看上下文构成与压缩")}`
    : ct("查看上下文预算与压缩");
  const contextAria = contextUsage
    ? contextHasWindow
      ? ct(contextEstimated
        ? "估算上下文用量 {pct}%"
        : "上下文用量 {pct}%", { pct: contextPct })
      : contextHasUsage
        ? ct("已用 {used} tokens", {
          used: formatContextTokens(contextUsage.used),
        })
        : ct("上下文预算尚未统计")
    : ct("查看上下文预算与压缩");
  const contextBreakdown = (contextUsage?.segments ?? [])
    .filter((segment) => segment.tokens > 0 && segment.name !== "input")
    .slice(-3)
    .map((segment) => (
      `${ct(CONTEXT_SEGMENT_LABELS[segment.name] ?? segment.name)} ${formatContextTokens(segment.tokens)}`
    ))
    .join(" · ");
  // An empty conversation has nothing to show: hide the strip (and its
  // context trigger) until a turn has actually produced usage/context data.
  const showStatusBar = Boolean(hasUsage || contextHasUsage);
  const totalTokens = usage ? usage.input + usage.output : 0;
  const cacheHitPct = usage && usage.input > 0
    ? Math.max(0, Math.min(100, Math.round((usage.cached / usage.input) * 100)))
    : 0;
  const uncachedInput = usage ? Math.max(0, usage.input - usage.cached) : 0;
  const contextSegments = (contextUsage?.segments ?? [])
    .filter((segment) => segment.tokens > 0 && segment.name !== "input");

  return (
    <div className={styles.wrap} ref={root}>
      {queued.length ? (
        <div className={styles.queueRow} data-testid="composer-queue">
          <span className={styles.queueLabel}>
            {ct("队列 {n}", { n: queued.length })}
          </span>
          {queued.map((entry, index) => {
            const item = typeof entry === "string"
              ? { key: `${entry}-${index}`, text: entry, status: undefined }
              : entry;
            return (
              <span
                key={item.key ?? `${item.text}-${index}`}
                className={styles.queueChip}
                title={item.status === "queued" ? ct("已发送到插话队列") : undefined}
              >
                {item.text.length > 32 ? `${item.text.slice(0, 32)}…` : item.text}
                <button
                  type="button"
                  aria-label={ct("撤回队列消息 {n}", { n: index + 1 })}
                  onClick={() => onRemoveQueued?.(index)}
                >
                  ×
                </button>
              </span>
            );
          })}
        </div>
      ) : null}
      {uploading > 0 ? (
        <p className={styles.fileError}>
          {ct("正在上传 {n} 个附件…", { n: uploading })}
        </p>
      ) : null}
      {fileError ? <p className={styles.fileError}>{fileError}</p> : null}
      {attachments.some((file) => file.workspaceError || file.reportError) ? (
        <p className={styles.fileError} data-testid="attachment-sync-errors">
          {attachments.flatMap((file) => {
            const errors = [file.workspaceError, file.reportError]
              .filter((item): item is string => Boolean(item));
            return errors.map((item) => `${file.name}: ${item}`);
          }).join("；")}
        </p>
      ) : null}
      {onTextAssist && value.trim() ? (
        <div className={styles.enhanceRow} data-testid="composer-enhance">
          <span className={styles.enhanceLabel}>{ct("输入增强")}</span>
          {ASSIST_ACTIONS.map(([action, label, title]) => (
            <button
              key={action}
              type="button"
              className={styles.enhanceBtn}
              data-testid={`composer-assist-${action}`}
              title={ct(title)}
              disabled={assisting !== null || busy}
              onClick={() => void applyAssist(action)}
            >
              {assisting === action ? ct("处理中…") : ct(label)}
            </button>
          ))}
          {assistError ? (
            <span className={styles.enhanceError} role="alert">{assistError}</span>
          ) : null}
        </div>
      ) : null}

      <div className={styles.composer} data-testid="composer-card">
        {menu ? (
          <div
            className={`${styles.popover} ${
              showToolMenu ? styles.toolPopover : ""
            }`}
            role="dialog"
            aria-label={ct("输入选项")}
          >
            {directMenu ? (
              <div className={styles.menuList}>
                {menu === "permission" ? (
                  <>
                    <div className={styles.menuTitle}>{ct("会话权限")}</div>
                    {PERMISSION_OPTIONS.map(([key, label, hint]) => (
                      <button
                        key={key}
                        type="button"
                        className={`${styles.menuItem} ${
                          permissionMode === key ? styles.menuItemOn : ""
                        }`}
                        data-testid={`composer-permission-${key}`}
                        onClick={() => {
                          onPermissionChange(key);
                          setMenu(null);
                        }}
                      >
                        <span>{ct(label)}</span>
                        <span className={styles.menuMeta}>{ct(hint)}</span>
                      </button>
                    ))}
                    <p className={styles.menuHint}>
                      {ct("仅影响后续消息；权限越高，可执行的操作越多。")}
                    </p>
                  </>
                ) : (
                  <>
                    <div className={styles.menuTitle}>{ct("选择模型（本会话）")}</div>
                    <input
                      type="search"
                      className={styles.modelSearch}
                      value={modelFilter}
                      onChange={(event) => setModelFilter(event.target.value)}
                      placeholder={ct("筛选模型…")}
                      aria-label={ct("筛选模型")}
                      data-testid="composer-model-search"
                    />
                    {models.length === 0 ? (
                      <p className={styles.menuEmpty}>
                        {ct("还没有可用模型，当前使用 FakeModel 模拟输出（仅开发/测试）；请在「管理 → 模型配置」接入提供商。")}
                      </p>
                    ) : filteredModels.length === 0 ? (
                      <p className={styles.menuEmpty}>{ct("没有匹配的模型")}</p>
                    ) : (
                      filteredModels.map((model) => (
                        <button
                          key={model.modelId}
                          type="button"
                          className={`${styles.menuItem} ${
                            modelValue === model.name ? styles.menuItemOn : ""
                          }`}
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
                        {ct("恢复默认模型")}
                      </button>
                    ) : null}
                    <Link className={styles.menuClear} to="/admin?tab=models">
                      {ct("管理模型")}
                    </Link>
                  </>
                )}
              </div>
            ) : showToolMenu ? (
              <div className={styles.toolShell}>
                <div className={styles.toolNav}>
                  <div className={styles.menuTitle}>{ct("更多工具")}</div>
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
                      {ct("选择左侧工具，配置本会话的知识库、连接器、子智能体或上下文。")}
                    </p>
                  ) : null}

            {menu === "kb" ? (
              <div className={styles.menuList}>
                <div className={styles.menuTitle}>{ct("知识库（可多选）")}</div>
                {kbs.length === 0 ? (
                  <p className={styles.menuEmpty}>
                    {ct("还没有知识库。到「知识」页创建并上传文档后即可在这里启用。")}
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
                      <span className={styles.menuMeta}>
                        {ct("{n} 文档", { n: kb.docCount })}
                      </span>
                    </label>
                  ))
                )}
                {kbIds.length ? (
                  <button
                    type="button"
                    className={styles.menuClear}
                    onClick={() => kbIds.forEach((id) => onToggleKb(id))}
                  >
                    {ct("全部关闭")}
                  </button>
                ) : null}
                <p className={styles.menuHint}>
                  {ct("启用的库会在每轮对话前检索，并把命中的片段作为依据交给模型。")}
                </p>
                <Link className={styles.menuClear} to="/knowledge">{ct("管理知识库")}</Link>
              </div>
            ) : null}

            {menu === "connector" ? (
              <div className={styles.menuList}>
                <div className={styles.menuTitle}>{ct("连接器（可多选）")}</div>
                {connectors.length === 0 ? (
                  <p className={styles.menuEmpty}>
                    {ct("还没有连接器实例。到「连接」页添加 MCP 或内置连接器。")}
                  </p>
                ) : (
                  connectors.map((connector) => (
                    <label key={connector.instanceId} className={styles.checkRow}>
                      <input
                        type="checkbox"
                        checked={connector.status === "active"
                          && connectorIds.includes(connector.instanceId)}
                        disabled={connector.status !== "active"}
                        onChange={() => onToggleConnector(connector.instanceId)}
                      />
                      <span className={styles.checkName}>{connector.displayName}</span>
                      <span className={styles.menuMeta}>
                        {connector.status === "active" ? ct("已连接")
                          : connector.status === "disabled" ? ct("已停用")
                            : connector.status === "error" ? ct("异常")
                              : connector.status === "pending" ? ct("待配置")
                                : ct("未激活")}
                      </span>
                    </label>
                  ))
                )}
                {connectorIds.length && onClearConnectors ? (
                  <button
                    type="button"
                    className={styles.menuClear}
                    data-testid="composer-connectors-clear"
                    onClick={onClearConnectors}
                  >
                    {ct("全部关闭")}
                  </button>
                ) : null}
                <p className={styles.menuHint}>
                  {ct("未显式选择时按连接器的默认开放策略生效；显式清空会禁用本会话全部连接器工具。")}
                </p>
                <Link className={styles.menuClear} to="/connections">
                  {ct("管理连接器")}
                </Link>
              </div>
            ) : null}

            {menu === "subagent" ? (
              <div className={styles.menuList}>
                <div className={styles.menuTitle}>{ct("子智能体（可多选）")}</div>
                {subagents.length === 0 ? (
                  <p className={styles.menuEmpty}>
                    {ct("当前专家还没有子智能体。到「个性化 → 子智能体」新建或从分类安装。")}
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
                        {subagent.model || ct("默认模型")}
                      </span>
                    </label>
                  ))
                )}
                <p className={styles.menuHint}>
                  {ct("选中的子智能体可读取工作区文件；写文件需要审批，不能再次委派。")}
                </p>
                <Link
                  className={styles.menuClear}
                  to="/personalization?tab=subagents"
                >
                  {ct("管理子智能体")}
                </Link>
              </div>
            ) : null}

            {menu === "expert" ? (
              <div className={styles.menuList}>
                <div className={styles.menuTitle}>{ct("专家")}</div>
                {experts.length === 0 ? (
                  <p className={styles.menuEmpty}>
                    {ct("暂无可用专家；先在「专家」页创建或发布。")}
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
                      <span className={styles.menuMeta}>{ct("插入提及")}</span>
                    </button>
                  ))
                )}
                <Link className={styles.menuClear} to="/agents">{ct("管理专家")}</Link>
              </div>
            ) : null}

            {menu === "skills" ? (
              <div className={styles.menuList}>
                <div className={styles.menuTitle}>{ct("技能")}</div>
                <p className={styles.menuHint}>
                  {ct("技能由专家装配，不能在单个会话里单独启停。到「个性化 → 技能」调整后，新消息立即使用新装配。")}
                </p>
                <Link className={styles.menuClear} to="/personalization?tab=skills">
                  {ct("打开技能设置")}
                </Link>
              </div>
            ) : null}

                </div>
              </div>
            ) : null}

            {menu === "slash" ? (
              <div className={styles.menuList}>
                <div className={styles.menuTitle}>{ct("命令")}</div>
                {commands.length ? commands.map((command) => (
                  <button
                    key={command.name}
                    type="button"
                    className={styles.menuItem}
                    onClick={() => runCommand(command)}
                  >
                    <span>{command.usage}</span>
                    <span className={styles.menuMeta}>{command.description}</span>
                  </button>
                )) : (
                  <p className={styles.menuEmpty}>
                    {slashCommandsLoading ? ct("正在加载命令…") : ct("暂无可用命令")}
                  </p>
                )}
              </div>
            ) : null}

            {menu === "mention" ? (
              <div className={styles.menuList}>
                <div className={styles.menuTitle}>{ct("引用")}</div>
                {experts.length ? (
                  <div className={styles.menuSection}>{ct("专家")}</div>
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
                    <span className={styles.menuMeta}>{ct("专家")}</span>
                  </button>
                ))}
                {kbs.length ? (
                  <div className={styles.menuSection}>{ct("知识库")}</div>
                ) : null}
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
                    <span className={styles.menuMeta}>
                      {ct("{n} 文档", { n: kb.docCount })}
                    </span>
                  </button>
                ))}
                {files.length ? (
                  <div className={styles.menuSection}>{ct("工作区文件")}</div>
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
                    {ct("暂无可引用项：发布专家、创建知识库或往工作区放文件后再试。")}
                  </p>
                ) : null}
              </div>
            ) : null}
          </div>
        ) : null}

        {attachments.length ? (
          <div className={styles.attachRow}>
            {attachments.map((file, index) => (
              <span
                key={`${file.id}-${index}`}
                className={styles.attachChip}
                title={file.mime}
              >
                <svg viewBox="0 0 24 24" aria-hidden="true">
                  <path d="M6 2h8l4 4v16H6zM14 2v4h4" />
                </svg>
                {file.name}
                {file.workspaceError || file.reportError ? (
                  <button
                    type="button"
                    data-testid={`attachment-retry-${file.id}`}
                    aria-label={ct("重试附件处理 {name}", { name: file.name })}
                    onClick={() => void retryAttachment(index)}
                    disabled={uploading > 0}
                  >
                    {ct("重试")}
                  </button>
                ) : null}
                <button
                  type="button"
                  aria-label={ct("移除附件 {name}", { name: file.name })}
                  onClick={() => setAttachments((current) =>
                    current.filter((_, i) => i !== index))}
                >
                  ×
                </button>
              </span>
            ))}
          </div>
        ) : null}

        <textarea
          ref={ref}
          className={styles.input}
          rows={1}
          placeholder={streaming
            ? ct("回复生成中；Enter 加入队列…")
            : ct("回复，或输入 / 命令、@ 文件…")}
          value={value}
          onChange={onChange}
          onKeyDown={onKeyDown}
          aria-label={ct("消息输入框")}
          disabled={disabled && status !== "waiting_approval"}
        />

        <div className={styles.toolbar}>
          <button
            type="button"
            className={styles.iconBtn}
            title={ct("更多工具：连接器、知识库、技能、专家、子智能体、审批")}
            aria-label={ct("更多工具")}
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
            title={maxUploadMb
              ? ct("添加附件（≤{mb}MB；上传到附件 CAS）", { mb: maxUploadMb })
              : ct("添加附件")}
            aria-label={ct("添加附件")}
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
            title={ct("提及专家、知识库或文件")}
            aria-label={ct("提及")}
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
            title={ct("命令")}
            aria-label={ct("命令")}
            onClick={() => setMenu(menu === "slash" ? null : "slash")}
          >
            <svg viewBox="0 0 24 24" aria-hidden="true">
              <path d="M4 17l6-6-6-6M12 19h8" />
            </svg>
          </button>
          <button
            type="button"
            className={`${styles.selectChip} ${styles.permissionChip}`}
            data-testid="composer-permission"
            title={ct("会话权限")}
            aria-label={ct("会话权限")}
            aria-haspopup="dialog"
            aria-expanded={menu === "permission"}
            onClick={() => setMenu(menu === "permission" ? null : "permission")}
          >
            <svg className={styles.permissionIcon} viewBox="0 0 24 24" aria-hidden="true">
              <path d="M12 3 19 6v5c0 4.6-2.9 8.2-7 10-4.1-1.8-7-5.4-7-10V6l7-3z" />
            </svg>
            <span className={styles.permissionLabel}>{ct(permissionLabel)}</span>
            <span className={styles.chev} aria-hidden="true">▾</span>
          </button>
          <button
            type="button"
            className={`${styles.selectChip} ${styles.modelChip}`}
            data-testid="composer-model"
            title={ct("选择模型（本会话）")}
            aria-label={ct("选择模型（本会话）")}
            aria-haspopup="dialog"
            aria-expanded={menu === "model"}
            onClick={() => {
              if (menu === "model") {
                setMenu(null);
                return;
              }
              setModelFilter("");
              setMenu("model");
            }}
          >
            <span className={styles.selectIcon} aria-hidden="true">⚙</span>
            <span className={styles.modelLabel}>{modelText}</span>
            <span className={styles.chev} aria-hidden="true">▾</span>
          </button>

          <div className={styles.right}>
            {streaming ? (
              <button
                type="button"
                className={`${styles.send} ${styles.stop}`}
                onClick={onStop}
                aria-label={ct("停止生成")}
                data-testid="composer-stop"
                title={ct("停止生成")}
              >
                ■
              </button>
            ) : (
              <button
                type="button"
                className={styles.send}
                onClick={submit}
                disabled={busy || uploading > 0 || (!value.trim() && attachments.length === 0)}
                aria-label={ct("发送")}
              >
                <svg viewBox="0 0 24 24" aria-hidden="true">
                  <path d="M22 2 11 13M22 2l-7 20-4-9-9-4 20-7z" />
                </svg>
              </button>
            )}
          </div>
        </div>
      </div>
      {showStatusBar ? (
        <div
          className={styles.statusDock}
          onMouseEnter={() => setStatusPopoverOpen(true)}
          onMouseLeave={() => setStatusPopoverOpen(false)}
          onFocusCapture={() => setStatusPopoverOpen(true)}
          onBlurCapture={(event) => {
            if (!event.currentTarget.contains(event.relatedTarget as Node | null)) {
              setStatusPopoverOpen(false);
            }
          }}
        >
          {statusPopoverOpen ? (
            <div
              className={styles.statusPopover}
              data-testid="chat-status-popover"
              role="tooltip"
            >
              <div className={styles.popoverHead}>
                <span>{ct("会话统计")}</span>
                <span>{ct("{n} 轮", { n: roundCount })}</span>
              </div>
              {hasUsage && usage ? (
                <>
                  <div className={styles.popoverMetric}>
                    <span>{ct("Token 用量")}</span>
                    <b>{totalTokens.toLocaleString()} tok</b>
                  </div>
                  <dl className={styles.popoverGrid}>
                    <dt>{ct("输入")}</dt>
                    <dd>{usage.input.toLocaleString()}</dd>
                    <dt>{ct("未缓存输入")}</dt>
                    <dd>{uncachedInput.toLocaleString()}</dd>
                    <dt>{ct("缓存读取")}</dt>
                    <dd>{usage.cached.toLocaleString()}</dd>
                    <dt>{ct("输出")}</dt>
                    <dd>{usage.output.toLocaleString()}</dd>
                    <dt>{ct("缓存命中")}</dt>
                    <dd><b>{cacheHitPct}%</b></dd>
                    {usage.costMicros > 0 ? (
                      <>
                        <dt>{ct("费用")}</dt>
                        <dd>¥{(usage.costMicros / 1_000_000).toFixed(4)}</dd>
                      </>
                    ) : null}
                  </dl>
                </>
              ) : null}
              {contextUsage ? (
                <div className={styles.popoverContext}>
                  <div className={styles.popoverMetric}>
                    <span>{ct("上下文已用")}</span>
                    <b>{contextHasWindow ? `${contextPct}%` : contextValue}</b>
                    <span className={styles.popoverMeta}>
                      {contextHasWindow
                        ? `${formatContextTokens(contextUsage.used)} / ${formatContextTokens(contextUsage.window)}`
                        : `${formatContextTokens(contextUsage.used)} tok`}
                    </span>
                  </div>
                  <div className={styles.popoverProgress} aria-hidden="true">
                    <span
                      className={contextIsHot ? styles.popoverProgressHot : undefined}
                      style={{ width: `${contextHasWindow ? contextPct : 0}%` }}
                    />
                  </div>
                  {contextSegments.length ? (
                    <div className={styles.popoverSegments}>
                      {contextSegments.map((segment) => {
                        const width = contextUsage.used > 0
                          ? Math.min(100, Math.round((segment.tokens / contextUsage.used) * 100))
                          : 0;
                        return (
                          <div
                            key={segment.name}
                            className={styles.popoverSegment}
                          >
                            <span>{ct(CONTEXT_SEGMENT_LABELS[segment.name] ?? segment.name)}</span>
                            <span className={styles.popoverSegmentBar} aria-hidden="true">
                              <span style={{ width: `${width}%` }} />
                            </span>
                            <b>{formatContextTokens(segment.tokens)}</b>
                          </div>
                        );
                      })}
                    </div>
                  ) : null}
                </div>
              ) : null}
              {!hasUsage && !contextUsage ? (
                <p className={styles.popoverEmpty}>{ct("暂无统计数据")}</p>
              ) : null}
            </div>
          ) : null}
          <div className={styles.statusBar} data-testid="chat-usage">
            {roundCount > 0 ? (
              <span className={styles.statusItem}>
                {ct("{n} 轮", { n: roundCount })}
              </span>
            ) : null}
            {hasUsage && usage ? (
              <>
                {roundCount > 0 ? <span className={styles.statusSep} aria-hidden="true" /> : null}
                <span className={styles.statusItem}>
                  {ct("总计")} <b>{formatContextTokens(totalTokens)}</b> tok
                </span>
                <span className={styles.statusSep} aria-hidden="true" />
                <span className={styles.statusItem}>
                  {ct("缓存命中")} <b>{cacheHitPct}%</b>
                </span>
              </>
            ) : null}
            {onOpenContext ? (
              <>
                {(roundCount > 0 || hasUsage) ? (
                  <span className={styles.statusSep} aria-hidden="true" />
                ) : null}
                <button
                  type="button"
                  className={`${styles.contextTrigger} ${
                    contextIsHot ? styles.contextTriggerHot : ""
                  }`}
                  data-testid="chat-context-open"
                  data-context-percent={contextPct}
                  data-context-window={contextHasWindow ? contextUsage?.window : undefined}
                  data-context-state={contextUsage
                    ? contextHasWindow ? "measured" : contextHasUsage ? "usage-only" : "empty"
                    : "loading"}
                  onClick={onOpenContext}
                  title={contextBreakdown
                    ? `${contextTitle} · ${contextBreakdown}`
                    : contextTitle}
                  aria-label={contextAria}
                >
                  <span className={styles.contextRing} aria-hidden="true">
                    <svg viewBox="0 0 24 24">
                      <circle cx="12" cy="12" r="9" className={styles.ringTrack} />
                      <circle
                        cx="12"
                        cy="12"
                        r="9"
                        pathLength={100}
                        strokeDasharray={`${contextPct} 100`}
                        className={`${styles.ringFill} ${
                          contextIsHot ? styles.ringHot : ""
                        }`}
                      />
                    </svg>
                  </span>
                  <span className={styles.contextValue}>{contextValue}</span>
                </button>
              </>
            ) : null}
          </div>
        </div>
      ) : null}

      <input
        ref={fileInput}
        type="file"
        multiple
        hidden
        accept=".md,.markdown,.txt,.csv,.json,.log,.ts,.tsx,.js,.py,.sql,.yaml,.yml,.pdf,.docx,.xlsx,.pptx,.png,.jpg,.jpeg,.gif,.webp,.zip"
        data-testid="composer-file"
        onChange={(event) => void addFiles(event.target.files)}
      />
    </div>
  );
}
