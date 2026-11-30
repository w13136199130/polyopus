/** Full workspace: left tree + right table/preview (Octop-like clarity). */

import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { useQuery } from "@tanstack/react-query";
import { Link, useSearchParams } from "react-router";
import { Button, Dialog, Empty, ErrorState, Loading } from "@/components/ui";
import { PageShell } from "@/layouts/PageShell";
import { useCan } from "@/lib/auth/permissions";
import { workspace } from "@/lib/api/endpoints";
import type { WorkspaceEntry } from "@/lib/api/wire";
import { FilePreview } from "@/features/chat/components/Dock";
import styles from "./WorkspacePage.module.css";

function labelOf(item: WorkspaceEntry): string {
  return displayName(item.path || item.name, item.name);
}

/** Display an upload without its storage hash prefix. */
function displayName(path: string, fallback = ""): string {
  const name = path.split("/").pop() || fallback;
  if (path.startsWith("uploads/")) return name.replace(/^[0-9a-f]{8}-/, "");
  return name;
}

function iconsFor(name: string): string {
  const lower = name.toLowerCase();
  if (lower.endsWith(".md")) return styles.fileMd;
  if (lower.endsWith(".json")) return styles.fileJson;
  if (/\.(png|jpe?g|gif|webp|svg)$/.test(lower)) return styles.fileImage;
  if (/\.(csv|tsv|xlsx?|db|sqlite)$/.test(lower)) return styles.fileData;
  return styles.fileText;
}

function sorted(items: WorkspaceEntry[]): WorkspaceEntry[] {
  return [...items].sort((left, right) => {
    if (left.type !== right.type) return left.type === "dir" ? -1 : 1;
    return left.name.localeCompare(right.name, "zh-Hans-CN");
  });
}

function findEntry(items: WorkspaceEntry[], path: string): WorkspaceEntry | null {
  for (const item of items) {
    if (item.path === path) return item;
    if (item.children?.length) {
      const found = findEntry(item.children, path);
      if (found) return found;
    }
  }
  return null;
}

function flatFiles(items: WorkspaceEntry[], out: WorkspaceEntry[] = []): WorkspaceEntry[] {
  for (const item of items) {
    if (item.type === "file") out.push(item);
    if (item.children?.length) flatFiles(item.children, out);
    if (out.length >= 500) break;
  }
  return out;
}

function formatSize(size: number): string {
  if (size < 1024) return `${size}B`;
  if (size < 1024 * 1024) return `${Math.round(size / 102.4) / 10}KB`;
  return `${Math.round(size / 1024 / 102.4) / 10}MB`;
}

function modifiedLabel(ts: number): string {
  if (!ts) return "—";
  const date = new Date(ts * 1000);
  return date.toLocaleString("zh-CN", {
    year: "numeric", month: "2-digit", day: "2-digit",
    hour: "2-digit", minute: "2-digit",
  });
}

async function readBase64(file: File): Promise<string> {
  const data = await new Promise<string>((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result ?? ""));
    reader.onerror = () => reject(new Error("读取文件失败"));
    reader.readAsDataURL(file);
  });
  return data.includes(",") ? data.slice(data.indexOf(",") + 1) : data;
}

interface Props {
  /** Passed by the chat side panel; the route reads them from the URL. */
  scope?: string;
  label?: string;
  onClose?: () => void;
  /** Side-panel width in px (chat layout); ignored by the route page. */
  width?: number;
}

export function WorkspacePage({
  scope: scopeProp, label: labelProp, onClose, width,
}: Props = {}) {
  const [params] = useSearchParams();
  const scope = scopeProp ?? params.get("scope") ?? "user";
  const label = labelProp ?? params.get("label") ?? "我的文件";
  const canWrite = useCan("chat:write");
  const treeQuery = useQuery({
    queryKey: ["workspace-page-tree", scope],
    queryFn: () => workspace.tree(scope),
  });
  const [dirPath, setDirPath] = useState("");
  const [preview, setPreview] = useState<string | null>(null);
  const [expanded, setExpanded] = useState<Set<string>>(new Set());
  const [search, setSearch] = useState("");
  const [uploading, setUploading] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  const [tidyOpen, setTidyOpen] = useState(false);
  const [tidyBusy, setTidyBusy] = useState(false);
  const fileInput = useRef<HTMLInputElement | null>(null);

  useEffect(() => {
    if (!onClose) return;
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  const tree = treeQuery.data;
  const items = useMemo(() => tree?.items ?? [], [tree]);
  const current = dirPath ? findEntry(items, dirPath) : null;
  const rows = sorted(current?.children ?? items);
  const files = flatFiles(items);
  const needle = search.trim().toLowerCase();
  const results = needle
    ? files.filter((item) =>
      `${labelOf(item)} ${item.path}`.toLowerCase().includes(needle)).slice(0, 80)
    : [];
  const segments = dirPath ? dirPath.split("/") : [];

  function refresh() {
    void treeQuery.refetch();
  }

  function selectDir(path: string) {
    setPreview(null);
    setSearch("");
    setDirPath(path);
    setExpanded((prev) => new Set(prev).add(path));
  }

  function toggleDir(path: string) {
    setExpanded((prev) => {
      const next = new Set(prev);
      if (next.has(path)) next.delete(path);
      else next.add(path);
      return next;
    });
  }

  async function upload(file: File) {
    setUploading(true);
    setNotice(null);
    try {
      await workspace.upload(scope, file.name, await readBase64(file), file.type);
      await treeQuery.refetch();
      setDirPath("uploads");
      setExpanded((prev) => new Set(prev).add("uploads"));
      setNotice(`已上传 ${file.name}`);
    } catch (cause) {
      setNotice(cause instanceof Error ? `上传失败：${cause.message}` : "上传失败");
    } finally {
      setUploading(false);
      if (fileInput.current) fileInput.current.value = "";
    }
  }

  async function tidy() {
    setTidyBusy(true);
    try {
      const result = await workspace.tidyRoot(scope);
      await treeQuery.refetch();
      setDirPath("");
      setPreview(null);
      setNotice(result.moved.length
        ? `已整理 ${result.moved.length} 个文件到 outputs/`
        : "根目录没有需要整理的文件");
      setTidyOpen(false);
    } catch (cause) {
      setNotice(cause instanceof Error ? `整理失败：${cause.message}` : "整理失败");
    } finally {
      setTidyBusy(false);
    }
  }

  const treeRows = useMemo(() => {
    function render(nodes: WorkspaceEntry[], depth: number): ReactNode {
      return sorted(nodes).map((item) => {
        const open = expanded.has(item.path);
        return (
          <div key={item.path}>
            <div
              className={`${styles.treeRow} ${
                dirPath === item.path && item.type === "dir" ? styles.treeRowOn : ""
              }`}
              style={{ paddingLeft: 8 + depth * 14 }}
            >
              {item.type === "dir" ? (
                <>
                  <button
                    type="button"
                    className={styles.chevronBtn}
                    aria-label={open ? "收起" : "展开"}
                    aria-expanded={open}
                    onClick={() => toggleDir(item.path)}
                  >
                    <svg
                      className={`${styles.chevron} ${open ? styles.chevronOpen : ""}`}
                      viewBox="0 0 24 24"
                    >
                      <path d="m9 6 6 6-6 6" />
                    </svg>
                  </button>
                  <button
                    type="button"
                    className={styles.treeName}
                    data-testid="workspace-tree-dir"
                    title={item.path}
                    onClick={() => {
                      selectDir(item.path);
                      if (!open) toggleDir(item.path);
                    }}
                    onDoubleClick={() => toggleDir(item.path)}
                  >
                    <svg className={styles.folderIcon} viewBox="0 0 24 24">
                      <path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z" />
                    </svg>
                    <span>{labelOf(item)}</span>
                  </button>
                </>
              ) : (
                <>
                  <span className={styles.chevronSpace} />
                  <button
                    type="button"
                    className={styles.treeName}
                    title={item.path}
                    onClick={() => setPreview(item.path)}
                  >
                    <svg className={`${styles.fileIcon} ${iconsFor(item.name)}`} viewBox="0 0 24 24">
                      <path d="M6 2h8l4 4v16H6zM14 2v4h4" />
                    </svg>
                    <span>{labelOf(item)}</span>
                  </button>
                </>
              )}
            </div>
            {item.type === "dir" && open && item.children?.length
              ? render(item.children, depth + 1)
              : null}
          </div>
        );
      });
    }
    return render(items, 0);
  }, [items, expanded, dirPath]);

  const content = (
    <>
      <div className={styles.layout}>
        <aside className={styles.rail} aria-label="工作区目录树">
          <button
            type="button"
            className={`${styles.treeRow} ${styles.treeRoot} ${
              dirPath === "" ? styles.treeRowOn : ""
            }`}
            onClick={() => selectDir("")}
          >
            <svg className={styles.folderIcon} viewBox="0 0 24 24">
              <path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z" />
            </svg>
            <span>工作区</span>
          </button>
          <div className={styles.treeScroll} data-testid="workspace-tree">
            {treeQuery.isLoading
              ? <Loading label="读取目录…" />
              : treeRows}
          </div>
        </aside>

        <section className={styles.main}>
          <div className={styles.crumb}>
            <button type="button" className={styles.crumbBtn} onClick={() => selectDir("")}>
              工作区
            </button>
            {segments.map((segment, index) => {
              const path = segments.slice(0, index + 1).join("/");
              return (
                <span key={path} className={styles.crumbPart}>
                  <span className={styles.crumbSep}>/</span>
                  <button
                    type="button"
                    className={styles.crumbBtn}
                    onClick={() => selectDir(path)}
                  >
                    {segment}
                  </button>
                </span>
              );
            })}
            {preview ? (
              <>
                <span className={styles.crumbSep}>/</span>
                <span className={styles.crumbFile}>{displayName(preview)}</span>
              </>
            ) : null}
          </div>

          {treeQuery.isError ? (
            <ErrorState message="工作区加载失败" onRetry={refresh} />
          ) : treeQuery.isLoading ? (
            <Loading label="读取工作区…" />
          ) : preview ? (
            <div className={styles.previewPane}>
              <FilePreview
                path={preview}
                scope={scope}
                onClose={() => setPreview(null)}
                onSaved={refresh}
              />
            </div>
          ) : (
            <>
              <div className={styles.toolbar}>
                <input
                  className={styles.search}
                  type="search"
                  placeholder="搜索工作区文件"
                  aria-label="搜索工作区文件"
                  value={search}
                  onChange={(event) => setSearch(event.target.value)}
                />
                <span className={styles.spacer} />
                <Button size="sm" variant="outline" onClick={refresh}>
                  刷新
                </Button>
                {canWrite ? (
                  <>
                    <input
                      ref={fileInput}
                      type="file"
                      hidden
                      data-testid="workspace-upload-input"
                      onChange={(event) => {
                        const file = event.target.files?.[0];
                        if (file) void upload(file);
                      }}
                    />
                    <Button
                      size="sm"
                      variant="outline"
                      loading={uploading}
                      data-testid="workspace-upload"
                      onClick={() => fileInput.current?.click()}
                    >
                      上传
                    </Button>
                    <Button
                      size="sm"
                      variant="outline"
                      data-testid="workspace-tidy"
                      onClick={() => setTidyOpen(true)}
                    >
                      整理
                    </Button>
                  </>
                ) : null}
              </div>
              {notice ? <p className={styles.notice}>{notice}</p> : null}
              {needle ? (
                <div className={styles.results} data-testid="workspace-search-results">
                  <p className={styles.resultHead}>搜索“{search}” · {results.length} 个文件</p>
                  {results.length === 0 ? (
                    <Empty title="没有匹配的文件" hint="换个关键词试试。" />
                  ) : results.map((item) => (
                    <button
                      key={item.path}
                      type="button"
                      className={styles.resultRow}
                      onClick={() => setPreview(item.path)}
                    >
                      <svg className={`${styles.fileIcon} ${iconsFor(item.name)}`} viewBox="0 0 24 24">
                        <path d="M6 2h8l4 4v16H6zM14 2v4h4" />
                      </svg>
                      <span>{labelOf(item)}</span>
                      <code>{item.path}</code>
                    </button>
                  ))}
                </div>
              ) : rows.length === 0 ? (
                <Empty
                  title={dirPath ? "这个目录是空的" : "工作区是空的"}
                  hint="模型产出或上传的文件会出现在这里。"
                />
              ) : (
                <table className={styles.table} data-testid="workspace-table">
                  <thead>
                    <tr>
                      <th>名称</th>
                      <th>类型</th>
                      <th>大小</th>
                      <th>修改时间</th>
                      <th aria-label="操作" />
                    </tr>
                  </thead>
                  <tbody>
                    {rows.map((item) => (
                      <tr
                        key={item.path}
                        className={styles.row}
                        data-testid="workspace-table-row"
                        onDoubleClick={() => {
                          if (item.type === "dir") selectDir(item.path);
                          else setPreview(item.path);
                        }}
                      >
                        <td>
                          <button
                            type="button"
                            className={styles.nameBtn}
                            title={item.path}
                            onClick={() => {
                              if (item.type === "dir") selectDir(item.path);
                              else setPreview(item.path);
                            }}
                          >
                            {item.type === "dir" ? (
                              <svg className={styles.folderIcon} viewBox="0 0 24 24">
                                <path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z" />
                              </svg>
                            ) : (
                              <svg
                                className={`${styles.fileIcon} ${iconsFor(item.name)}`}
                                viewBox="0 0 24 24"
                              >
                                <path d="M6 2h8l4 4v16H6zM14 2v4h4" />
                              </svg>
                            )}
                            <span>{labelOf(item)}</span>
                          </button>
                        </td>
                        <td className={styles.muted}>
                          {item.type === "dir" ? "文件夹" : "文件"}
                        </td>
                        <td className={styles.muted}>
                          {item.type === "dir" ? "—" : formatSize(item.size ?? 0)}
                        </td>
                        <td className={styles.muted}>{modifiedLabel(item.modified ?? 0)}</td>
                        <td className={styles.rowEnd}>
                          {item.type === "file" ? (
                            <button
                              type="button"
                              className={styles.rowAction}
                              title="预览"
                              aria-label={`预览 ${labelOf(item)}`}
                              onClick={() => setPreview(item.path)}
                            >
                              <svg viewBox="0 0 24 24">
                                <path d="M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7S2 12 2 12z" />
                                <circle cx="12" cy="12" r="3" />
                              </svg>
                            </button>
                          ) : null}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}
              {tree?.truncated ? <p className={styles.muted}>仅显示前 500 项。</p> : null}
            </>
          )}
        </section>
      </div>

      <Dialog
        open={tidyOpen}
        onOpenChange={setTidyOpen}
        title="整理根目录？"
        width={420}
        align="top"
        footer={(
          <>
            <Button variant="secondary" onClick={() => setTidyOpen(false)}>取消</Button>
            <Button
              data-testid="workspace-tidy-confirm"
              loading={tidyBusy}
              onClick={() => void tidy()}
            >
              整理
            </Button>
          </>
        )}
      >
        <p className={styles.dialogText}>
          根目录的普通文件会移动到「outputs/」；重名自动加序号，
          历史产物引用会同步更新。目录与隐藏文件保持不变。
        </p>
      </Dialog>
    </>
  );

  if (onClose) {
    return (
      <aside
        className={styles.sidePane}
        style={width ? { width, flexBasis: width } : undefined}
        aria-label="工作区"
        data-testid="workspace-side-pane"
      >
        <header className={styles.overlayHead}>
          <div>
            <h1 className={styles.panelTitle}>工作区</h1>
            <p className={styles.overlaySub}>
              {label} · {scope === "user" ? "个人文件" : "专家文件"}
            </p>
          </div>
          <span className={styles.spacer} />
          <Button
            size="sm"
            variant="outline"
            data-testid="workspace-overlay-close"
            onClick={onClose}
          >
            收起
          </Button>
        </header>
        <div className={styles.sideBody}>{content}</div>
      </aside>
    );
  }

  return (
    <PageShell
      title="工作区"
      subtitle={`${label} · ${scope === "user" ? "个人文件" : "专家文件"}`}
      actions={(
        <Link to="/chat">
          <Button size="sm" variant="outline">返回对话</Button>
        </Link>
      )}
    >
      {content}
    </PageShell>
  );
}
