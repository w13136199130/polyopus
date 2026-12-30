import { useQuery } from "@tanstack/react-query";
import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { useNavigate } from "react-router";
import { Button, Dialog, Empty, Loading } from "@/components/ui";
import { useCan } from "@/lib/auth/permissions";
import { workspace, workspaceDownloadUrl } from "@/lib/api/endpoints";
import { MarkdownView } from "@/components/markdown/MarkdownView";
import { summarizeTrace } from "../message-trace";
import type { TraceEvent, WorkspaceEntry, WorkspaceTree } from "@/lib/api/wire";
import { getLocale } from "@/lib/i18n";
import { chatText, useChatT } from "@/lib/chatI18n";
import styles from "./Dock.module.css";

export type DockTab = "files" | "workspace" | "browser" | "trace" | "terminal";

const TABS: Array<[DockTab, string]> = [
  ["files", "文件"],
  ["workspace", "工作区"],
  ["browser", "浏览器"],
  ["trace", "轨迹"],
  ["terminal", "终端"],
];

interface Props {
  threadId: string | null;
  scope: string;
  scopeLabel: string;
  tab: DockTab;
  onTab: (tab: DockTab) => void;
  onClose: () => void;
  trace: TraceEvent[] | undefined;
  traceLoading: boolean;
  onOpenTrace: () => void;
  tree: WorkspaceTree | undefined;
  treeLoading: boolean;
  /** Refresh the workspace tree after files change. */
  onRefreshTree?: () => void;
  /** Open the full workspace overlay (chat stays mounted behind it). */
  onExpandWorkspace?: () => void;
  /** Current width in px (drag handle in ChatPage). */
  width?: number;
  /** Open a file from a chat file card. */
  requestedPreview?: { path: string; key: number } | null;
  onConsumedPreview?: () => void;
}

const DIR_HINTS: Record<string, string> = {
  outputs: "产出目录",
  uploads: "附件目录",
};

function labelOf(item: WorkspaceEntry): string {
  if (item.path.startsWith("uploads/") && item.type === "file") {
    return item.name.replace(/^[0-9a-f]{8}-/, "");
  }
  return item.name;
}

function flatFiles(
  items: WorkspaceEntry[], out: WorkspaceEntry[] = [],
): WorkspaceEntry[] {
  for (const item of items) {
    if (item.type === "file") out.push(item);
    else if (item.children?.length) flatFiles(item.children, out);
    if (out.length >= 200) break;
  }
  return out;
}

function sortedItems(items: WorkspaceEntry[]): WorkspaceEntry[] {
  return [...items].sort((left, right) => {
    if (left.type !== right.type) return left.type === "dir" ? -1 : 1;
    return left.name.localeCompare(
      right.name,
      getLocale() === "en-US" ? "en" : "zh-Hans-CN",
    );
  });
}

function modifiedLabel(ts: number): string {
  if (!ts) return "—";
  const date = new Date(ts * 1000);
  const now = new Date();
  const time = date.toLocaleTimeString(getLocale() === "en-US" ? "en-US" : "zh-CN", {
    hour: "2-digit", minute: "2-digit",
  });
  if (date.getFullYear() === now.getFullYear()) {
    return `${date.getMonth() + 1}/${date.getDate()} ${time}`;
  }
  return `${date.getFullYear()}/${date.getMonth() + 1}/${date.getDate()}`;
}

function fileTree(
  items: WorkspaceEntry[],
  onOpen: (path: string) => void,
  expanded: Set<string>,
  onToggle: (path: string) => void,
  depth = 0,
): ReactNode {
  return sortedItems(items).map((item) => {
    const isOpen = expanded.has(item.path);
    return (
      <div key={item.path}>
        <div className={styles.treeRow} style={{ paddingLeft: 6 + depth * 14 }}>
          <span className={styles.nameCell}>
            {item.type === "dir" ? (
              <button
                type="button"
                className={styles.dirToggle}
                aria-expanded={isOpen}
                title={DIR_HINTS[item.name] ? chatText(DIR_HINTS[item.name]) : item.path}
                onClick={() => onToggle(item.path)}
              >
                <svg
                  className={`${styles.chevron} ${isOpen ? styles.chevronOpen : ""}`}
                  viewBox="0 0 24 24"
                  aria-hidden="true"
                >
                  <path d="m9 6 6 6-6 6" />
                </svg>
                <svg className={styles.folderIcon} viewBox="0 0 24 24" aria-hidden="true">
                  <path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z" />
                </svg>
                <span className={styles.name}>{labelOf(item)}</span>
              </button>
            ) : (
              <>
                <svg className={styles.fileIcon} viewBox="0 0 24 24" aria-hidden="true">
                  <path d="M6 2h8l4 4v16H6zM14 2v4h4" />
                </svg>
                <button
                  type="button"
                  className={styles.fileLink}
                  title={item.path}
                  onClick={() => onOpen(item.path)}
                >
                  {labelOf(item)}
                </button>
                <button
                  type="button"
                  className={styles.rowAction}
                  title={chatText("预览")}
                  aria-label={chatText("预览 {path}", { path: labelOf(item) })}
                  onClick={() => onOpen(item.path)}
                >
                  <svg viewBox="0 0 24 24" aria-hidden="true">
                    <path d="M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7S2 12 2 12z" />
                    <circle cx="12" cy="12" r="3" />
                  </svg>
                </button>
              </>
            )}
          </span>
          <span className={styles.sizeCell}>
            {item.type === "dir" ? "—" : formatSize(item.size ?? 0)}
          </span>
          <span className={styles.timeCell}>{modifiedLabel(item.modified ?? 0)}</span>
        </div>
        {item.type === "dir" && isOpen && item.children?.length
          ? fileTree(item.children, onOpen, expanded, onToggle, depth + 1)
          : null}
      </div>
    );
  });
}

type PreviewKind = "markdown" | "text" | "image" | "pdf" | "audio" | "video";

function previewKind(path: string): PreviewKind {
  const lower = path.toLowerCase();
  if (/\.(md|markdown)$/.test(lower)) return "markdown";
  if (/\.(png|jpe?g|gif|webp|bmp|svg)$/.test(lower)) return "image";
  if (lower.endsWith(".pdf")) return "pdf";
  if (/\.(mp3|wav|ogg|m4a|aac)$/.test(lower)) return "audio";
  if (/\.(mp4|webm|mov|m4v)$/.test(lower)) return "video";
  return "text";
}

export function FilePreview({
  path, scope, onClose, onSaved,
}: {
  path: string;
  scope: string;
  onClose: () => void;
  onSaved?: () => void;
}) {
  const ct = useChatT();
  const kind = previewKind(path);
  const media = kind === "image" || kind === "pdf"
    || kind === "audio" || kind === "video";
  const file = useQuery({
    queryKey: ["workspace-file", scope, path],
    queryFn: () => workspace.file(scope, path),
    staleTime: 5_000,
    enabled: !media,
  });
  const isUpload = path.startsWith("uploads/");
  const isMarkdown = kind === "markdown";
  const mediaUrl = workspaceDownloadUrl(scope, path, true);
  const displayPath = path.replace(/^uploads\/[0-9a-f]{8}-/, "uploads/");
  const editorRef = useRef<HTMLTextAreaElement | null>(null);
  const [editing, setEditing] = useState(false);
  const [source, setSource] = useState(false);
  const [text, setText] = useState("");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    setEditing(false);
    setSource(false);
    setError(null);
  }, [path]);

  async function submit() {
    setSaving(true);
    setError(null);
    try {
      await workspace.saveFile(scope, path, text);
      setEditing(false);
      await file.refetch();
      onSaved?.();
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : ct("保存失败"));
    } finally {
      setSaving(false);
    }
  }

  function surround(prefix: string, suffix: string, placeholder: string) {
    const node = editorRef.current;
    const start = node?.selectionStart ?? text.length;
    const end = node?.selectionEnd ?? text.length;
    const selected = text.slice(start, end) || placeholder;
    const next = text.slice(0, start) + prefix + selected + suffix + text.slice(end);
    setText(next);
    requestAnimationFrame(() => {
      node?.focus();
      const caret = start + prefix.length + selected.length;
      node?.setSelectionRange(caret, caret);
    });
  }

  function linePrefix(prefix: string) {
    const node = editorRef.current;
    const start = node?.selectionStart ?? text.length;
    const lineStart = text.lastIndexOf("\n", Math.max(0, start - 1)) + 1;
    setText(text.slice(0, lineStart) + prefix + text.slice(lineStart));
    requestAnimationFrame(() => {
      node?.focus();
      node?.setSelectionRange(start + prefix.length, start + prefix.length);
    });
  }

  function insertBlock(block: string) {
    const node = editorRef.current;
    const start = node?.selectionStart ?? text.length;
    const prefix = start > 0 && !text.slice(0, start).endsWith("\n") ? "\n" : "";
    const next = `${text.slice(0, start)}${prefix}${block}${text.slice(start)}`;
    setText(next);
    requestAnimationFrame(() => {
      node?.focus();
      const caret = start + prefix.length + block.length;
      node?.setSelectionRange(caret, caret);
    });
  }

  return (
    <div className={styles.preview}>
      <div className={styles.previewHead}>
        <code>{displayPath}</code>
        {!editing && !media && !file.isLoading && !file.isError ? (
          <span className={styles.viewToggle}>
            <button
              type="button"
              className={!source ? styles.viewToggleOn : undefined}
              data-testid="workspace-file-preview"
              onClick={() => setSource(false)}
            >
              {ct("预览")}
            </button>
            <button
              type="button"
              className={source ? styles.viewToggleOn : undefined}
              data-testid="workspace-file-source"
              onClick={() => setSource(true)}
            >
              {ct("源码")}
            </button>
          </span>
        ) : null}
        {!editing && !media && !file.isLoading && !file.isError ? (
          <Button
            size="sm"
            variant="outline"
            data-testid="workspace-file-edit"
            onClick={() => {
              setText(file.data?.content ?? "");
              setEditing(true);
            }}
          >
            {ct("编辑")}
          </Button>
        ) : null}
        {editing ? (
          <>
            <Button size="sm" variant="ghost" onClick={() => setEditing(false)}>{ct("取消")}</Button>
            <Button
              size="sm"
              data-testid="workspace-file-save"
              loading={saving}
              onClick={() => void submit()}
            >
              {ct("保存")}
            </Button>
          </>
        ) : null}
        <a
          className={styles.downloadLink}
          href={workspaceDownloadUrl(scope, path)}
          download
        >
          {ct("下载")}
        </a>
        <button
          type="button"
          className={styles.previewClose}
          onClick={onClose}
          aria-label={ct("关闭预览")}
        >
          ×
        </button>
      </div>
      {kind === "image" ? (
        <div className={styles.mediaWrap} data-testid="workspace-image-preview">
          <img className={styles.mediaImage} src={mediaUrl} alt={displayPath} />
        </div>
      ) : kind === "pdf" ? (
        <iframe
          className={styles.mediaFrame}
          src={mediaUrl}
          title={displayPath}
          data-testid="workspace-pdf-preview"
        />
      ) : kind === "audio" ? (
        <div className={styles.mediaWrap} data-testid="workspace-audio-preview">
          <audio className={styles.mediaAudio} src={mediaUrl} controls />
        </div>
      ) : kind === "video" ? (
        <div className={styles.mediaWrap} data-testid="workspace-video-preview">
          <video className={styles.mediaVideo} src={mediaUrl} controls />
        </div>
      ) : file.isLoading ? (
        <Loading label={ct("读取文件…")} />
      ) : file.isError ? (
        <p className={styles.errorText}>
          {isUpload
            ? ct("无法预览（二进制或过大），可点击下载查看。")
            : ct("无法预览（二进制或过大）。")}
        </p>
      ) : editing ? (
        <>
          {error ? <p className={styles.errorText}>{error}</p> : null}
          {isMarkdown ? (
            <div className={styles.mdToolbar} data-testid="markdown-toolbar">
              {([
                ["H1", () => linePrefix("# ")],
                ["H2", () => linePrefix("## ")],
                ["B", () => surround("**", "**", ct("加粗文本"))],
                ["I", () => surround("*", "*", ct("斜体文本"))],
                ["•", () => linePrefix("- ")],
                ["1.", () => linePrefix("1. ")],
                [">", () => linePrefix("> ")],
                ["`", () => surround("`", "`", ct("代码"))],
                [ct("表格"), () => insertBlock(
                  `| ${ct("列 1")} | ${ct("列 2")} |\n| --- | --- |\n| ${ct("内容")} | ${ct("内容")} |\n`,
                )],
                [ct("链接"), () => surround("[", "](https://)", ct("链接文本"))],
              ] as Array<[string, () => void]>).map(([label, action]) => (
                <button
                  key={label}
                  type="button"
                  className={styles.mdTool}
                  onClick={action}
                >
                  {label}
                </button>
              ))}
            </div>
          ) : null}
          <textarea
            ref={editorRef}
            className={styles.editor}
            data-testid="workspace-file-editor"
            value={text}
            onChange={(event) => setText(event.target.value)}
            spellCheck={false}
          />
          {isMarkdown ? (
            <>
              <div className={styles.mdHint}>{ct("Markdown 实时预览")}</div>
              <div className={styles.mdPreview} data-testid="markdown-live-preview">
                <MarkdownView content={text || " "} compact />
              </div>
            </>
          ) : null}
        </>
      ) : source ? (
        <pre className={styles.pre} data-testid="workspace-file-source-view">
          {file.data?.content}
        </pre>
      ) : isMarkdown ? (
        <div className={styles.mdPreview} data-testid="markdown-preview">
          <MarkdownView content={file.data?.content ?? ""} compact />
        </div>
      ) : (
        <pre className={styles.pre}>{file.data?.content}</pre>
      )}
    </div>
  );
}

function formatSize(size: number): string {
  if (size < 1024) return `${size}B`;
  if (size < 1024 * 1024) return `${Math.round(size / 102.4) / 10}KB`;
  return `${Math.round(size / 1024 / 102.4) / 10}MB`;
}

type TraceCategory = "turn" | "message" | "user" | "tool" | "approval" | "context";

interface TraceRowView {
  category: TraceCategory;
  label: string;
  summary: string;
  tone: "info" | "ok" | "warn" | "bad" | "neutral";
}

function preview(value: unknown, max = 90): string {
  if (value == null) return "";
  const text = typeof value === "string" ? value : JSON.stringify(value);
  return text.length > max ? `${text.slice(0, max)}…` : text;
}

function traceRow(event: TraceEvent): TraceRowView | null {
  const payload = event.payload as Record<string, unknown>;
  switch (event.type) {
    case "turn.queued":
      return { category: "turn", label: chatText("回合"), tone: "neutral", summary: chatText("消息入队") };
    case "message.user":
      return {
        category: "user", label: chatText("用户"), tone: "info",
        summary: preview(payload.content, 110),
      };
    case "message.assistant":
      return {
        category: "message", label: chatText("回复"), tone: "ok",
        summary: preview(payload.content, 110),
      };
    case "turn.started":
      return {
        category: "turn", label: chatText("回合"), tone: "info",
        summary: chatText("模型 {model} 开始", { model: String(payload.model ?? "") }),
      };
    case "turn.finished":
      return {
        category: "turn", label: chatText("回合"), tone: "ok",
        summary: chatText("结束 · {status}", { status: String(payload.status ?? "") }),
      };
    case "turn.cancel_requested":
      return { category: "turn", label: chatText("回合"), tone: "warn", summary: chatText("收到停止请求") };
    case "turn.requeued":
      return {
        category: "turn", label: chatText("回合"), tone: "warn",
        summary: payload.reason === "edit" ? chatText("编辑后重跑") : chatText("重新生成"),
      };
    case "message.started":
      return { category: "message", label: chatText("回复"), tone: "info", summary: chatText("开始生成") };
    case "message.completed": {
      const blocks = Array.isArray(payload.blocks) ? payload.blocks : [];
      const text = blocks
        .filter((block) => (block as { type?: string }).type === "text")
        .map((block) => String((block as { text?: string }).text ?? ""))
        .join("");
      return {
        category: "message", label: chatText("回复"), tone: "ok",
        summary: preview(text) || chatText("回复完成"),
      };
    }
    case "tool.started":
      return {
        category: "tool", label: chatText("工具"), tone: "info",
        summary: `${String(payload.name ?? "tool")} ${preview(payload.args_preview, 70)}`,
      };
    case "tool.completed":
      return {
        category: "tool", label: chatText("工具"), tone: "ok",
        summary: preview(payload.output, 90) || chatText("工具输出已返回"),
      };
    case "tool.failed":
      return {
        category: "tool", label: chatText("工具"), tone: "bad",
        summary: `${String(payload.code ?? chatText("失败"))} ${preview(payload.message, 70)}`,
      };
    case "tool.indeterminate":
      return {
        category: "tool", label: chatText("工具"), tone: "warn",
        summary: `${String(payload.code ?? chatText("结果未知"))} ${preview(payload.message, 70)}`,
      };
    case "approval.requested":
      return {
        category: "approval", label: chatText("审批"), tone: "warn",
        summary: chatText("等待确认 · {tool}", { tool: String(payload.tool ?? "") }),
      };
    case "approval.resolved":
      return {
        category: "approval", label: chatText("审批"), tone: "ok",
        summary: chatText("已处理 · {decision}", { decision: String(payload.decision ?? "") }),
      };
    case "context.knowledge": {
      const citations = Array.isArray(payload.citations) ? payload.citations : [];
      return {
        category: "context", label: chatText("上下文"), tone: "neutral",
        summary: chatText("知识库命中 {n} 条", { n: citations.length }),
      };
    }
    default:
      // message.delta / message.reasoning are high-volume; the final text and
      // reasoning are already in the message card.
      return null;
  }
}

function payloadText(event: TraceEvent): string {
  const text = JSON.stringify(event.payload, null, 2) ?? "";
  return text.length > 8_000 ? `${text.slice(0, 8_000)}…` : text;
}

/**
 * Right-hand Dock (prototype `.dock`): 文件/工作区/浏览器/轨迹/终端.
 * Files and the terminal come from real backend data; the browser tab is an
 * honest empty state because v1.0 has no browser session backend.
 */
export function Dock({
  threadId, scope, scopeLabel, tab, onTab, onClose, trace, traceLoading, tree,
  treeLoading, onOpenTrace, onRefreshTree, width, requestedPreview,
  onConsumedPreview, onExpandWorkspace,
}: Props) {
  const ct = useChatT();
  const navigate = useNavigate();
  const [preview, setPreview] = useState<string | null>(null);
  const openFullWorkspace = () => {
    if (onExpandWorkspace) {
      onExpandWorkspace();
      return;
    }
    navigate(
      `/workspace?scope=${encodeURIComponent(scope)}&label=${encodeURIComponent(scopeLabel)}`,
    );
  };

  useEffect(() => {
    if (!requestedPreview) return;
    setPreview(requestedPreview.path);
    onConsumedPreview?.();
  }, [requestedPreview, onConsumedPreview]);
  const [expanded, setExpanded] = useState<Set<string>>(new Set());
  const [treeQuery, setTreeQuery] = useState("");
  const [tidyOpen, setTidyOpen] = useState(false);
  const [tidyBusy, setTidyBusy] = useState(false);
  const [tidyNote, setTidyNote] = useState<string | null>(null);
  const chatWrite = useCan("chat:write");
  const visibleItems = tree?.items ?? [];
  const rows = (trace ?? [])
    .map((event) => ({ event, row: traceRow(event) }))
    .filter((item) => item.row !== null)
    .slice(-200);

  const toolEvents = (trace ?? []).filter((event) =>
    event.type === "tool.started"
    || event.type === "tool.completed"
    || event.type === "tool.failed"
    || event.type === "tool.indeterminate",
  );

  // 文件 = this conversation's tool-produced files; 工作区 = the full tree.
  const sessionFiles = useMemo(() => {
    const seen = new Map<string, number | undefined>();
    for (const turn of summarizeTrace(trace).values()) {
      for (const file of turn.files) {
        if (!seen.has(file.path)) seen.set(file.path, file.bytes);
      }
    }
    return Array.from(seen.entries()).reverse();
  }, [trace]);

  return (
    <aside
      className={styles.dock}
      aria-label={ct("会话 Dock")}
      style={width ? { width, flexBasis: width } : undefined}
    >
      <div className={styles.head}>
        {TABS.map(([id, label]) => (
          <button
            key={id}
            type="button"
            className={`${styles.tab} ${tab === id ? styles.tabOn : ""}`}
            aria-selected={tab === id}
            role="tab"
            onClick={() => onTab(id)}
            data-testid={`dock-${id}`}
          >
            {ct(label)}
          </button>
        ))}
        <span className={styles.spacer} />
        <button
          type="button"
          className={styles.expand}
          title={ct("在全屏工作区打开")}
          aria-label={ct("在全屏工作区打开")}
          data-testid="dock-expand-workspace"
          onClick={openFullWorkspace}
        >
          ⤢
        </button>
        <button type="button" className={styles.close} onClick={onClose} aria-label={ct("关闭 Dock")}>
          ×
        </button>
      </div>

      <div className={styles.body}>
        {preview ? (
          <FilePreview
            path={preview}
            scope={scope}
            onClose={() => setPreview(null)}
            onSaved={onRefreshTree}
          />
        ) : null}

        {!preview && tab === "files" ? (
          !threadId ? (
            <p className={styles.hint}>{ct("先打开一个会话。")}</p>
          ) : sessionFiles.length === 0 ? (
            <Empty
              title={ct("本会话还没有文件改动")}
              hint={ct("模型写入文件后会出现在这里；完整目录见「工作区」。")}
            />
          ) : (
            <>
              <p className={styles.crumb}>{ct("本会话文件 · {n}", { n: sessionFiles.length })}</p>
              <div className={styles.fileList} data-testid="dock-session-files">
                {sessionFiles.map(([path, bytes]) => (
                  <div key={path} className={styles.fileRow} data-testid="dock-session-file">
                    <svg className={styles.fileIcon} viewBox="0 0 24 24" aria-hidden="true">
                      <path d="M6 2h8l4 4v16H6zM14 2v4h4" />
                    </svg>
                    <button
                      type="button"
                      className={styles.fileLink}
                      onClick={() => setPreview(path)}
                    >
                      {path}
                    </button>
                    {bytes ? <span className={styles.hint}>{formatSize(bytes)}</span> : null}
                    <button
                      type="button"
                      className={styles.rowAction}
                      title={ct("预览")}
                      aria-label={ct("预览 {path}", { path })}
                      onClick={() => setPreview(path)}
                    >
                      <svg viewBox="0 0 24 24" aria-hidden="true">
                        <path d="M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7S2 12 2 12z" />
                        <circle cx="12" cy="12" r="3" />
                      </svg>
                    </button>
                  </div>
                ))}
              </div>
            </>
          )
        ) : null}

        {!preview && tab === "workspace" ? (
          treeLoading ? (
            <Loading label={ct("读取工作区…")} />
          ) : !tree?.items.length ? (
            <Empty title={ct("工作区是空的")} hint={ct("模型用工具写文件后会出现在这里。")} />
          ) : (
            <>
              <p className={styles.crumb}>{ct("工作区 / {scope}", { scope: scopeLabel })}</p>
              <div className={styles.treeSearch}>
                <input
                  className={styles.searchInput}
                  type="search"
                  placeholder={ct("搜索工作区文件")}
                  aria-label={ct("搜索工作区文件")}
                  data-testid="workspace-search"
                  value={treeQuery}
                  onChange={(event) => setTreeQuery(event.target.value)}
                />
                <button
                  type="button"
                  className={styles.refreshBtn}
                  title={ct("刷新工作区")}
                  aria-label={ct("刷新工作区")}
                  onClick={() => onRefreshTree?.()}
                >
                  ↻
                </button>
                {chatWrite && tree.items.some((item) => item.type === "file") ? (
                  <button
                    type="button"
                    className={styles.tidyBtn}
                    data-testid="workspace-tidy"
                    title={ct("把根目录文件整理到 产出/")}
                    onClick={() => setTidyOpen(true)}
                  >
                    {ct("整理")}
                  </button>
                ) : null}
                <button
                  type="button"
                  className={styles.tidyBtn}
                  data-testid="workspace-expand"
                  title={ct("在全屏工作区打开")}
                  onClick={openFullWorkspace}
                >
                  {ct("展开")}
                </button>
              </div>
              {tidyNote ? <p className={styles.tidyNote}>{tidyNote}</p> : null}
              {treeQuery.trim() ? (
                <div data-testid="workspace-search-results">
                  {flatFiles(visibleItems)
                    .filter((item) => {
                      const needle = treeQuery.trim().toLowerCase();
                      return `${labelOf(item)} ${item.path}`.toLowerCase().includes(needle);
                    })
                    .slice(0, 50)
                    .map((item) => (
                      <div key={item.path} className={styles.row}>
                        <span className={styles.icon} aria-hidden="true">▤</span>
                        <button
                          type="button"
                          className={styles.fileLink}
                          onClick={() => setPreview(item.path)}
                        >
                          {labelOf(item)}
                        </button>
                        <span className={styles.searchPath} title={item.path}>
                          {item.path}
                        </span>
                        <button
                          type="button"
                          className={styles.rowAction}
                          title={ct("预览")}
                          aria-label={ct("预览 {path}", { path: labelOf(item) })}
                          onClick={() => setPreview(item.path)}
                        >
                          <svg viewBox="0 0 24 24" aria-hidden="true">
                            <path d="M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7S2 12 2 12z" />
                            <circle cx="12" cy="12" r="3" />
                          </svg>
                        </button>
                      </div>
                    ))}
                </div>
              ) : (
                <>
                  <div className={styles.treeHead}>
                    <span>{ct("名称")}</span>
                    <span>{ct("大小")}</span>
                    <span>{ct("修改时间")}</span>
                  </div>
                  {fileTree(
                    visibleItems,
                    setPreview,
                    expanded,
                    (path) => setExpanded((current) => {
                      const next = new Set(current);
                      if (next.has(path)) next.delete(path);
                      else next.add(path);
                      return next;
                    }),
                  )}
                </>
              )}
              {tree?.truncated ? <p className={styles.hint}>{ct("仅显示前 500 项。")}</p> : null}
            </>
          )
        ) : null}

        {tab === "browser" ? (
          <Empty title={ct("还没有浏览器会话")} hint={ct("工具打开网页后会出现在这里（v1.1）。")} />
        ) : null}

        {tab === "trace" ? (
          !threadId ? (
            <p className={styles.hint}>{ct("先打开一个会话。")}</p>
          ) : traceLoading && !trace ? (
            <Loading label={ct("读取轨迹…")} />
          ) : rows.length === 0 ? (
            <Empty title={ct("还没有运行记录")} hint={ct("发送消息后，模型、工具与审批步骤会出现在这里。")} />
          ) : (
            <>
              <div className={styles.traceTools}>
                <span className={styles.traceTitle}>{ct("本会话全部轨迹")}</span>
                <span className={styles.spacer} />
                <button
                  type="button"
                  className={styles.openFull}
                  onClick={onOpenTrace}
                  data-testid="trace-open-full"
                >
                  {ct("展开完整轨迹")}
                </button>
                <span className={styles.hint}>{ct("{n} 条", { n: rows.length })}</span>
              </div>
              <div className={styles.traceList}>
                {rows.map(({ event, row }) => (
                  <details
                    key={`${event.seq}-${event.type}`}
                    className={styles.traceRow}
                    data-testid="trace-row"
                  >
                    <summary className={styles.traceHead}>
                      <span className={styles.time}>
                        {new Date(event.ts * 1000).toLocaleTimeString(getLocale() === "en-US" ? "en-US" : "zh-CN", {
                          hour: "2-digit", minute: "2-digit", second: "2-digit",
                        })}
                      </span>
                      <span className={`${styles.traceBadge} ${styles[row!.tone]}`}>
                        {row!.label}
                      </span>
                      <span className={styles.traceType}>{event.type}</span>
                      <span className={styles.traceSummary}>{row!.summary}</span>
                    </summary>
                    <div className={styles.traceDetail}>
                      <dl className={styles.traceMeta}>
                        <dt>seq</dt><dd>{event.seq > 0 ? event.seq : "message"}</dd>
                        <dt>turn</dt><dd>{event.turnId ?? "—"}</dd>
                        <dt>run</dt><dd>{event.runId ?? "—"}</dd>
                        <dt>{ct("时间")}</dt><dd>{new Date(event.ts * 1000).toLocaleString(getLocale() === "en-US" ? "en-US" : "zh-CN")}</dd>
                      </dl>
                      <div className={styles.tracePayloadHead}>{ct("输入 / 输出 / 原始载荷")}</div>
                      <pre className={styles.tracePayload}>{payloadText(event)}</pre>
                    </div>
                  </details>
                ))}
              </div>
            </>
          )
        ) : null}

        {tab === "terminal" ? (
          !threadId ? (
            <p className={styles.hint}>{ct("先打开一个会话。")}</p>
          ) : toolEvents.length === 0 ? (
            <Empty title={ct("还没有工具调用")} hint={ct("模型执行工具时，命令与输出会显示在这里。")} />
          ) : (
            <div className={styles.terminal}>
              {toolEvents.map((event) => {
                const payload = event.payload as Record<string, unknown>;
                if (event.type === "tool.started") {
                  return (
                    <div key={event.seq} className={styles.termCmd}>
                      $ {String(payload.name ?? "tool")} {String(payload.args_preview ?? "")}
                    </div>
                  );
                }
                if (event.type === "tool.failed") {
                  return (
                    <div key={event.seq} className={styles.termErr}>
                      ✗ {String(payload.code ?? "TOOL_FAILED")} {String(payload.message ?? "")}
                    </div>
                  );
                }
                return (
                  <div key={event.seq} className={styles.termOut}>
                    {String(payload.output ?? "").slice(0, 800)}
                  </div>
                );
              })}
            </div>
          )
        ) : null}
      </div>

      <Dialog
        open={tidyOpen}
        onOpenChange={setTidyOpen}
        title={ct("整理根目录？")}
        width={400}
        align="top"
        footer={
          <>
            <Button variant="secondary" onClick={() => setTidyOpen(false)}>{ct("取消")}</Button>
            <Button
              data-testid="workspace-tidy-confirm"
              loading={tidyBusy}
              onClick={() => {
                setTidyBusy(true);
                setTidyNote(null);
                workspace.tidyRoot(scope)
                  .then((result) => {
                    setTidyOpen(false);
                    setPreview(null);
                    setExpanded(new Set());
                    setTidyNote(
                      result.moved.length
                        ? ct("已整理 {n} 个文件到 产出/", { n: result.moved.length })
                        : ct("根目录没有需要整理的文件"),
                    );
                    onRefreshTree?.();
                  })
                  .catch((cause: unknown) => {
                    setTidyNote(
                      cause instanceof Error
                        ? ct("整理失败：{error}", { error: cause.message })
                        : ct("整理失败"),
                    );
                  })
                  .finally(() => setTidyBusy(false));
              }}
            >
              {ct("整理")}
            </Button>
          </>
        }
      >
        <p className={styles.dialogText}>
          {ct("根目录的普通文件会移动到「产出」（outputs/）；重名自动加序号，历史产物引用会同步更新。目录与隐藏文件保持不变。")}
        </p>
      </Dialog>

    </aside>
  );
}
