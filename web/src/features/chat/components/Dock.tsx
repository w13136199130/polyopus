import { useQuery } from "@tanstack/react-query";
import { useEffect, useMemo, useState, type ReactNode } from "react";
import { Button, Dialog, Empty, Loading } from "@/components/ui";
import { useCan } from "@/lib/auth/permissions";
import {
  useDeleteAgentFile,
  useRenameAgentFile,
  useSaveAgentFile,
} from "@/features/agents/api";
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

const DRAFT_DIR = /\.polyopus\/tenants\/[^/]+\/agents\/([^/]+)\/draft$/;

function fileTree(
  items: WorkspaceEntry[],
  onOpen: (path: string) => void,
  canWrite: boolean,
  onCreateDraft: ((dir: string, agentId: string) => void) | undefined,
  depth = 0,
): ReactNode {
  return items.map((item) => {
    const draft = item.type === "dir" ? DRAFT_DIR.exec(item.path) : null;
    const displayName = item.path.startsWith("uploads/")
      ? item.name.replace(/^[0-9a-f]{8}-/, "")
      : item.name;
    return (
      <div key={item.path}>
        <div className={styles.row} style={{ paddingLeft: 6 + depth * 14 }}>
          <span className={styles.icon} aria-hidden="true">
            {item.type === "dir" ? "▸" : "▤"}
          </span>
          {item.type === "dir" ? (
            <span className={styles.name}>{item.name}</span>
          ) : (
            <button
              type="button"
              className={styles.fileLink}
              title={item.path}
              onClick={() => onOpen(item.path)}
            >
              {displayName}
            </button>
          )}
          {canWrite && draft && onCreateDraft ? (
            <button
              type="button"
              className={styles.dirAction}
              data-testid={`workspace-draft-add-${draft[1]}`}
              title="在 draft 中新建文件"
              aria-label={`在 ${item.name} 中新建文件`}
              onClick={() => onCreateDraft(item.path, draft[1])}
            >
              ＋
            </button>
          ) : null}
          {item.size ? <span className={styles.hint}>{formatSize(item.size)}</span> : null}
        </div>
        {item.children?.length
          ? fileTree(item.children, onOpen, canWrite, onCreateDraft, depth + 1)
          : null}
      </div>
    );
  });
}

const DRAFT_FILE = /\.polyopus\/tenants\/[^/]+\/agents\/([^/]+)\/draft\/([^/]+)$/;

function draftTarget(path: string): { agentId: string; name: string } | null {
  const match = DRAFT_FILE.exec(path);
  return match ? { agentId: match[1], name: match[2] } : null;
}

function FilePreview({
  path, onClose, onSaved,
}: {
  path: string;
  onClose: () => void;
  onSaved?: () => void;
}) {
  const file = useQuery({
    queryKey: ["workspace-file", path],
    queryFn: () => workspace.file(path),
    staleTime: 5_000,
  });
  const target = draftTarget(path);
  const isUpload = path.startsWith("uploads/");
  const canWrite = useCan("agent:write");
  const save = useSaveAgentFile(target?.agentId ?? "");
  const rename = useRenameAgentFile(target?.agentId ?? "");
  const remove = useDeleteAgentFile(target?.agentId ?? "");
  const [editing, setEditing] = useState(false);
  const [renaming, setRenaming] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const [renameTo, setRenameTo] = useState("");
  const [text, setText] = useState("");
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    setEditing(false);
    setRenaming(false);
    setDeleting(false);
    setError(null);
  }, [path]);

  const editable = Boolean(target && canWrite);

  function startEdit() {
    setText(file.data?.content ?? "");
    setError(null);
    setEditing(true);
  }

  function submit() {
    if (!target) return;
    setError(null);
    save.mutate(
      { name: target.name, content: text },
      {
        onSuccess: () => {
          setEditing(false);
          void file.refetch();
          onSaved?.();
        },
        onError: (cause) => {
          setError(cause instanceof Error ? cause.message : "保存失败");
        },
      },
    );
  }

  function submitRename() {
    if (!target || !renameTo.trim()) return;
    setError(null);
    rename.mutate(
      { name: target.name, to: renameTo.trim() },
      {
        onSuccess: () => {
          setRenaming(false);
          onSaved?.();
          onClose();
        },
        onError: (cause) => {
          setError(cause instanceof Error ? cause.message : "重命名失败");
        },
      },
    );
  }

  function submitDelete() {
    if (!target) return;
    setError(null);
    remove.mutate(target.name, {
      onSuccess: () => {
        setDeleting(false);
        onSaved?.();
        onClose();
      },
      onError: (cause) => {
        setError(cause instanceof Error ? cause.message : "删除失败");
      },
    });
  }

  return (
    <div className={styles.preview}>
      <div className={styles.previewHead}>
        <code>{path}</code>
        {target ? <span className={styles.previewBadge}>草稿 · 可编辑</span> : null}
        {isUpload ? (
          <a
            className={styles.downloadLink}
            href={workspaceDownloadUrl(path)}
            download
          >
            下载
          </a>
        ) : null}
        {editing ? (
          <>
            <Button size="sm" variant="ghost" onClick={() => setEditing(false)}>取消</Button>
            <Button
              size="sm"
              data-testid="workspace-file-save"
              loading={save.isPending}
              disabled={!text.trim()}
              onClick={submit}
            >
              保存
            </Button>
          </>
        ) : (
          <>
            {editable ? (
              <>
                <Button
                  size="sm"
                  variant="outline"
                  data-testid="workspace-file-edit"
                  disabled={file.isLoading || file.isError}
                  onClick={startEdit}
                >
                  编辑
                </Button>
                <Button
                  size="sm"
                  variant="outline"
                  data-testid="workspace-file-rename"
                  disabled={file.isLoading || file.isError}
                  onClick={() => {
                    setRenameTo(target?.name ?? "");
                    setRenaming(true);
                  }}
                >
                  重命名
                </Button>
                <Button
                  size="sm"
                  variant="outlineDanger"
                  data-testid="workspace-file-delete"
                  disabled={file.isLoading || file.isError}
                  onClick={() => setDeleting(true)}
                >
                  删除
                </Button>
              </>
            ) : null}
            <button
              type="button"
              className={styles.previewClose}
              onClick={onClose}
              aria-label="关闭预览"
            >
              ×
            </button>
          </>
        )}
      </div>
      {file.isLoading ? (
        <Loading label="读取文件…" />
      ) : file.isError ? (
        <p className={styles.errorText}>
          {isUpload ? "无法预览（二进制或过大），可点击下载查看。" : "无法预览（二进制或过大）。"}
        </p>
      ) : editing ? (
        <>
          {error ? <p className={styles.errorText}>{error}</p> : null}
          <textarea
            className={styles.editor}
            data-testid="workspace-file-editor"
            value={text}
            onChange={(event) => setText(event.target.value)}
            spellCheck={false}
          />
        </>
      ) : (
        <pre className={styles.pre}>{file.data?.content}</pre>
      )}

      <Dialog
        open={renaming}
        onOpenChange={setRenaming}
        title="重命名文件"
        width={380}
        align="top"
        footer={
          <>
            <Button variant="secondary" onClick={() => setRenaming(false)}>取消</Button>
            <Button
              data-testid="workspace-rename-save"
              loading={rename.isPending}
              disabled={!renameTo.trim()}
              onClick={submitRename}
            >
              保存
            </Button>
          </>
        }
      >
        <label className={styles.field}>
          新文件名
          <input
            data-testid="workspace-rename-input"
            value={renameTo}
            onChange={(event) => setRenameTo(event.target.value)}
          />
        </label>
        {error ? <p className={styles.errorText}>{error}</p> : null}
      </Dialog>

      <Dialog
        open={deleting}
        onOpenChange={setDeleting}
        title="删除文件？"
        width={380}
        align="top"
        footer={
          <>
            <Button variant="secondary" onClick={() => setDeleting(false)}>取消</Button>
            <Button
              variant="danger"
              data-testid="workspace-delete-confirm"
              loading={remove.isPending}
              onClick={submitDelete}
            >
              删除
            </Button>
          </>
        }
      >
        <p className={styles.dialogText}>将删除草稿文件 {target?.name}；发布版本不受影响。</p>
        {error ? <p className={styles.errorText}>{error}</p> : null}
      </Dialog>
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
  threadId, tab, onTab, onClose, trace, traceLoading, tree, treeLoading,
  onOpenTrace, onRefreshTree,
}: Props) {
  const [preview, setPreview] = useState<string | null>(null);
  const canWrite = useCan("agent:write");
  const [createDraft, setCreateDraft] = useState<{ dir: string; agentId: string } | null>(null);
  const [createName, setCreateName] = useState("");
  const [createContent, setCreateContent] = useState("");
  const [createError, setCreateError] = useState<string | null>(null);
  const createFile = useSaveAgentFile(createDraft?.agentId ?? "");

  function submitCreate() {
    const name = createName.trim();
    if (!createDraft || !name) return;
    setCreateError(null);
    createFile.mutate(
      { name, content: createContent },
      {
        onSuccess: (file) => {
          const directory = createDraft.dir;
          setCreateDraft(null);
          setCreateName("");
          setCreateContent("");
          onRefreshTree?.();
          setPreview(`${directory}/${file.name}`);
        },
        onError: (cause) => {
          setCreateError(cause instanceof Error ? cause.message : "创建失败");
        },
      },
    );
  }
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
            onClose={() => setPreview(null)}
            onSaved={onRefreshTree}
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
              {fileTree(
                tree.items,
                setPreview,
                canWrite,
                (dir, agentId) => {
                  setCreateDraft({ dir, agentId });
                  setCreateName("");
                  setCreateContent("");
                  setCreateError(null);
                },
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
        open={createDraft !== null}
        onOpenChange={(open) => {
          if (!open) setCreateDraft(null);
        }}
        title="新建专家文件"
        description={createDraft?.dir}
        width={460}
        align="top"
        footer={
          <>
            <Button variant="secondary" onClick={() => setCreateDraft(null)}>取消</Button>
            <Button
              data-testid="workspace-create-save"
              loading={createFile.isPending}
              disabled={!createName.trim()}
              onClick={submitCreate}
            >
              创建
            </Button>
          </>
        }
      >
        <div className={styles.form}>
          <label className={styles.field}>
            文件名
            <input
              data-testid="workspace-create-name"
              value={createName}
              placeholder="AGENTS.md"
              onChange={(event) => setCreateName(event.target.value)}
            />
          </label>
          <label className={styles.field}>
            内容
            <textarea
              data-testid="workspace-create-content"
              rows={6}
              value={createContent}
              onChange={(event) => setCreateContent(event.target.value)}
            />
          </label>
          {createError ? <p className={styles.errorText}>{createError}</p> : null}
        </div>
      </Dialog>
    </aside>
  );
}
