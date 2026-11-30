import { useQuery } from "@tanstack/react-query";
import { useMemo, useState, type ReactNode } from "react";
import { Button, Dialog, Empty, Loading } from "@/components/ui";
import { useCan } from "@/lib/auth/permissions";
import { workspace, workspaceDownloadUrl } from "@/lib/api/endpoints";
import { summarizeTrace } from "../message-trace";
import type { TraceEvent, WorkspaceEntry, WorkspaceTree } from "@/lib/api/wire";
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
  tab: DockTab;
  onTab: (tab: DockTab) => void;
  onClose: () => void;
  trace: TraceEvent[] | undefined;
  traceLoading: boolean;
  onOpenTrace: () => void;
  tree: WorkspaceTree | undefined;
  treeLoading: boolean;
  /** Refresh the workspace tree after an expert file is saved from here. */
  onRefreshTree?: () => void;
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
    return left.name.localeCompare(right.name, "zh-Hans-CN");
  });
}

function modifiedLabel(ts: number): string {
  if (!ts) return "—";
  const date = new Date(ts * 1000);
  const now = new Date();
  const time = date.toLocaleTimeString("zh-CN", {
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
                title={DIR_HINTS[item.name] ?? item.path}
                onClick={() => onToggle(item.path)}
              >
                <span className={styles.icon} aria-hidden="true">
                  {isOpen ? "▾" : "▸"}
                </span>
                <span className={styles.name}>{labelOf(item)}</span>
              </button>
            ) : (
              <>
                <span className={styles.icon} aria-hidden="true">▤</span>
                <button
                  type="button"
                  className={styles.fileLink}
                  title={item.path}
                  onClick={() => onOpen(item.path)}
                >
                  {labelOf(item)}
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

function FilePreview({
  path, scope, onClose,
}: {
  path: string;
  scope: string;
  onClose: () => void;
}) {
  const file = useQuery({
    queryKey: ["workspace-file", scope, path],
    queryFn: () => workspace.file(scope, path),
    staleTime: 5_000,
  });
  const isUpload = path.startsWith("uploads/");

  return (
    <div className={styles.preview}>
      <div className={styles.previewHead}>
        <code>{path}</code>
        {isUpload ? (
          <a
            className={styles.downloadLink}
            href={workspaceDownloadUrl(scope, path)}
            download
          >
            下载
          </a>
        ) : null}
        <button
          type="button"
          className={styles.previewClose}
          onClick={onClose}
          aria-label="关闭预览"
        >
          ×
        </button>
      </div>
      {file.isLoading ? (
        <Loading label="读取文件…" />
      ) : file.isError ? (
        <p className={styles.errorText}>
          {isUpload ? "无法预览（二进制或过大），可点击下载查看。" : "无法预览（二进制或过大）。"}
        </p>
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
      return { category: "turn", label: "回合", tone: "neutral", summary: "消息入队" };
    case "message.user":
      return {
        category: "user", label: "用户", tone: "info",
        summary: preview(payload.content, 110),
      };
    case "message.assistant":
      return {
        category: "message", label: "回复", tone: "ok",
        summary: preview(payload.content, 110),
      };
    case "turn.started":
      return {
        category: "turn", label: "回合", tone: "info",
        summary: `模型 ${String(payload.model ?? "")} 开始`,
      };
    case "turn.finished":
      return {
        category: "turn", label: "回合", tone: "ok",
        summary: `结束 · ${String(payload.status ?? "")}`,
      };
    case "turn.cancel_requested":
      return { category: "turn", label: "回合", tone: "warn", summary: "收到停止请求" };
    case "turn.requeued":
      return {
        category: "turn", label: "回合", tone: "warn",
        summary: payload.reason === "edit" ? "编辑后重跑" : "重新生成",
      };
    case "message.started":
      return { category: "message", label: "回复", tone: "info", summary: "开始生成" };
    case "message.completed": {
      const blocks = Array.isArray(payload.blocks) ? payload.blocks : [];
      const text = blocks
        .filter((block) => (block as { type?: string }).type === "text")
        .map((block) => String((block as { text?: string }).text ?? ""))
        .join("");
      return {
        category: "message", label: "回复", tone: "ok",
        summary: preview(text) || "回复完成",
      };
    }
    case "tool.started":
      return {
        category: "tool", label: "工具", tone: "info",
        summary: `${String(payload.name ?? "tool")} ${preview(payload.args_preview, 70)}`,
      };
    case "tool.completed":
      return {
        category: "tool", label: "工具", tone: "ok",
        summary: preview(payload.output, 90) || "工具输出已返回",
      };
    case "tool.failed":
      return {
        category: "tool", label: "工具", tone: "bad",
        summary: `${String(payload.code ?? "失败")} ${preview(payload.message, 70)}`,
      };
    case "approval.requested":
      return {
        category: "approval", label: "审批", tone: "warn",
        summary: `等待确认 · ${String(payload.tool ?? "")}`,
      };
    case "approval.resolved":
      return {
        category: "approval", label: "审批", tone: "ok",
        summary: `已处理 · ${String(payload.decision ?? "")}`,
      };
    case "context.knowledge": {
      const citations = Array.isArray(payload.citations) ? payload.citations : [];
      return {
        category: "context", label: "上下文", tone: "neutral",
        summary: `知识库命中 ${citations.length} 条`,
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
  threadId, scope, tab, onTab, onClose, trace, traceLoading, tree, treeLoading,
  onOpenTrace, onRefreshTree,
}: Props) {
  const [preview, setPreview] = useState<string | null>(null);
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
    || event.type === "tool.failed",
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
    <aside className={styles.dock} aria-label="会话 Dock">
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
            {label}
          </button>
        ))}
        <span className={styles.spacer} />
        <button type="button" className={styles.close} onClick={onClose} aria-label="关闭 Dock">
          ×
        </button>
      </div>

      <div className={styles.body}>
        {preview ? (
          <FilePreview
            path={preview}
            scope={scope}
            onClose={() => setPreview(null)}
          />
        ) : null}

        {!preview && tab === "files" ? (
          !threadId ? (
            <p className={styles.hint}>先打开一个会话。</p>
          ) : sessionFiles.length === 0 ? (
            <Empty
              title="本会话还没有文件改动"
              hint="模型写入文件后会出现在这里；完整目录见「工作区」。"
            />
          ) : (
            <>
              <p className={styles.crumb}>本会话文件 · {sessionFiles.length}</p>
              <div className={styles.fileList} data-testid="dock-session-files">
                {sessionFiles.map(([path, bytes]) => (
                  <button
                    key={path}
                    type="button"
                    className={styles.fileRow}
                    data-testid="dock-session-file"
                    onClick={() => setPreview(path)}
                  >
                    <span className={styles.icon} aria-hidden="true">▤</span>
                    <span className={styles.name}>{path}</span>
                    {bytes ? <span className={styles.hint}>{formatSize(bytes)}</span> : null}
                  </button>
                ))}
              </div>
            </>
          )
        ) : null}

        {!preview && tab === "workspace" ? (
          treeLoading ? (
            <Loading label="读取工作区…" />
          ) : !tree?.items.length ? (
            <Empty title="工作区是空的" hint="模型用工具写文件后会出现在这里。" />
          ) : (
            <>
              <p className={styles.crumb}>工作区 / {tree?.root.split(/[\\/]/).pop()}</p>
              <div className={styles.treeSearch}>
                <input
                  className={styles.searchInput}
                  type="search"
                  placeholder="搜索工作区文件"
                  aria-label="搜索工作区文件"
                  data-testid="workspace-search"
                  value={treeQuery}
                  onChange={(event) => setTreeQuery(event.target.value)}
                />
                <button
                  type="button"
                  className={styles.refreshBtn}
                  title="刷新工作区"
                  aria-label="刷新工作区"
                  onClick={() => onRefreshTree?.()}
                >
                  ↻
                </button>
                {chatWrite && tree.items.some((item) => item.type === "file") ? (
                  <button
                    type="button"
                    className={styles.tidyBtn}
                    data-testid="workspace-tidy"
                    title="把根目录文件整理到 产出/"
                    onClick={() => setTidyOpen(true)}
                  >
                    整理
                  </button>
                ) : null}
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
                      </div>
                    ))}
                </div>
              ) : (
                <>
                  <div className={styles.treeHead}>
                    <span>名称</span>
                    <span>大小</span>
                    <span>修改时间</span>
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
              {tree?.truncated ? <p className={styles.hint}>仅显示前 500 项。</p> : null}
            </>
          )
        ) : null}

        {tab === "browser" ? (
          <Empty title="还没有浏览器会话" hint="工具打开网页后会出现在这里（v1.1）。" />
        ) : null}

        {tab === "trace" ? (
          !threadId ? (
            <p className={styles.hint}>先打开一个会话。</p>
          ) : traceLoading && !trace ? (
            <Loading label="读取轨迹…" />
          ) : rows.length === 0 ? (
            <Empty title="还没有运行记录" hint="发送消息后，模型、工具与审批步骤会出现在这里。" />
          ) : (
            <>
              <div className={styles.traceTools}>
                <span className={styles.traceTitle}>本会话全部轨迹</span>
                <span className={styles.spacer} />
                <button
                  type="button"
                  className={styles.openFull}
                  onClick={onOpenTrace}
                  data-testid="trace-open-full"
                >
                  展开完整轨迹
                </button>
                <span className={styles.hint}>{rows.length} 条</span>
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
                        {new Date(event.ts * 1000).toLocaleTimeString("zh-CN", {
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
                        <dt>时间</dt><dd>{new Date(event.ts * 1000).toLocaleString("zh-CN")}</dd>
                      </dl>
                      <div className={styles.tracePayloadHead}>输入 / 输出 / 原始载荷</div>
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
            <p className={styles.hint}>先打开一个会话。</p>
          ) : toolEvents.length === 0 ? (
            <Empty title="还没有工具调用" hint="模型执行工具时，命令与输出会显示在这里。" />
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
        title="整理根目录？"
        width={400}
        align="top"
        footer={
          <>
            <Button variant="secondary" onClick={() => setTidyOpen(false)}>取消</Button>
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
                        ? `已整理 ${result.moved.length} 个文件到 产出/`
                        : "根目录没有需要整理的文件",
                    );
                    onRefreshTree?.();
                  })
                  .catch((cause: unknown) => {
                    setTidyNote(
                      cause instanceof Error ? `整理失败：${cause.message}` : "整理失败",
                    );
                  })
                  .finally(() => setTidyBusy(false));
              }}
            >
              整理
            </Button>
          </>
        }
      >
        <p className={styles.dialogText}>
          根目录的普通文件会移动到「产出」（outputs/）；重名自动加序号，
          历史产物引用会同步更新。目录与隐藏文件保持不变。
        </p>
      </Dialog>

    </aside>
  );
}
