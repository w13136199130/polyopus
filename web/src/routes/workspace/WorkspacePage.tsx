/** Full workspace: left tree + right table/preview (Octop-like clarity). */

import {
  useEffect, useMemo, useRef, useState,
  type DragEvent as ReactDragEvent, type ReactNode,
} from "react";
import { useQuery } from "@tanstack/react-query";
import { Link, useSearchParams } from "react-router";
import { Button, Dialog, Empty, ErrorState, Loading, useToast } from "@/components/ui";
import { PageShell } from "@/layouts/PageShell";
import { useCan } from "@/lib/auth/permissions";
import { workspace } from "@/lib/api/endpoints";
import type { WorkspaceDoc, WorkspaceEntry } from "@/lib/api/wire";
import { MarkdownView } from "@/components/markdown/MarkdownView";
import { FilePreview } from "@/features/chat/components/Dock";
import styles from "./WorkspacePage.module.css";

const SOURCE_LABELS: Record<WorkspaceDoc["source"], string> = {
  expert_config: "专家配置",
  user_profile: "账号资料",
  memory: "记忆服务",
  unavailable: "尚未接入",
};

function labelOf(item: WorkspaceEntry): string {
  return displayName(item.path || item.name, item.name);
}

/** Display an upload without its storage hash prefix. */
function displayName(path: string, fallback = ""): string {
  const name = path.split("/").pop() || fallback;
  if (path.startsWith("uploads/")) return name.replace(/^[0-9a-f]{8}-/, "");
  return name;
}

const MANAGED_ROOTS = new Set(["outputs", "notes", "uploads"]);

function joinPath(base: string, name: string): string {
  return base ? `${base}/${name}` : name;
}

function parentPath(path: string): string {
  const index = path.lastIndexOf("/");
  return index < 0 ? "" : path.slice(0, index);
}

function leafName(path: string): string {
  return path.split("/").pop() ?? path;
}

function isManagedRoot(item: WorkspaceEntry): boolean {
  return item.type === "dir"
    && !item.path.includes("/")
    && MANAGED_ROOTS.has(item.path);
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
  /** Render only the workspace body, for a parent-owned modal header. */
  modal?: boolean;
}

export function WorkspacePage({
  scope: scopeProp, label: labelProp, onClose, width, modal = false,
}: Props = {}) {
  const [params] = useSearchParams();
  const scope = scopeProp ?? params.get("scope") ?? "user";
  const label = labelProp ?? params.get("label") ?? "我的文件";
  const canWrite = useCan("chat:write");
  const treeQuery = useQuery({
    queryKey: ["workspace-page-tree", scope],
    queryFn: () => workspace.tree(scope),
  });
  const docsQuery = useQuery({
    queryKey: ["workspace-page-docs", scope],
    queryFn: () => workspace.docs(scope),
  });
  const [dirPath, setDirPath] = useState("");
  const [preview, setPreview] = useState<string | null>(null);
  const [doc, setDoc] = useState<WorkspaceDoc | null>(null);
  const [docSource, setDocSource] = useState(false);
  const [expanded, setExpanded] = useState<Set<string>>(new Set());
  const [search, setSearch] = useState("");
  const [uploading, setUploading] = useState(false);
  const toast = useToast();
  const [tidyOpen, setTidyOpen] = useState(false);
  const [tidyBusy, setTidyBusy] = useState(false);
  const [folderOpen, setFolderOpen] = useState(false);
  const [folderName, setFolderName] = useState("");
  const [folderBusy, setFolderBusy] = useState(false);
  const [renameTarget, setRenameTarget] = useState<WorkspaceEntry | null>(null);
  const [renameValue, setRenameValue] = useState("");
  const [renameBusy, setRenameBusy] = useState(false);
  const [deleteTarget, setDeleteTarget] = useState<WorkspaceEntry | null>(null);
  const [deleteBusy, setDeleteBusy] = useState(false);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [batchDeleteOpen, setBatchDeleteOpen] = useState(false);
  const [batchBusy, setBatchBusy] = useState(false);
  const [dropTarget, setDropTarget] = useState<string | null>(null);
  const dragPaths = useRef<string[]>([]);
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
  const docs = docsQuery.data?.items ?? [];
  const current = dirPath ? findEntry(items, dirPath) : null;
  const rows = sorted(current?.children ?? items);
  const files = flatFiles(items);
  const needle = search.trim().toLowerCase();
  const results = needle
    ? files.filter((item) =>
      `${labelOf(item)} ${item.path}`.toLowerCase().includes(needle)).slice(0, 80)
    : [];
  const segments = dirPath ? dirPath.split("/") : [];
  const selectablePaths = rows
    .filter((item) => !isManagedRoot(item))
    .map((item) => item.path);
  const allSelected = selectablePaths.length > 0
    && selectablePaths.every((path) => selected.has(path));

  function refresh() {
    void treeQuery.refetch();
  }

  function selectDir(path: string) {
    setPreview(null);
    setDoc(null);
    setSearch("");
    setSelected(new Set());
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

  function openFile(path: string) {
    setDoc(null);
    setDocSource(false);
    setPreview(path);
  }

  function openDoc(next: WorkspaceDoc) {
    setPreview(null);
    setDocSource(false);
    setDoc(next);
  }

  function topLevel(paths: string[]): string[] {
    return paths.filter((path) => !paths.some(
      (other) => other !== path && path.startsWith(`${other}/`),
    ));
  }

  function toggleSelected(path: string) {
    setSelected((prev) => {
      const next = new Set(prev);
      if (next.has(path)) next.delete(path);
      else next.add(path);
      return next;
    });
  }

  function toggleAll() {
    setSelected(allSelected ? new Set() : new Set(selectablePaths));
  }

  function startDrag(event: ReactDragEvent, item: WorkspaceEntry) {
    if (!canWrite || isManagedRoot(item)) {
      event.preventDefault();
      return;
    }
    const base = selected.has(item.path) ? [...selected] : [item.path];
    dragPaths.current = topLevel(base.filter((path) => !MANAGED_ROOTS.has(path)));
    event.dataTransfer.effectAllowed = "move";
    event.dataTransfer.setData("text/plain", dragPaths.current.join("\n"));
  }

  function overDir(event: ReactDragEvent, dest: string) {
    if (!dragPaths.current.length) return;
    event.preventDefault();
    event.dataTransfer.dropEffect = "move";
    setDropTarget(dest);
  }

  function endDrag() {
    dragPaths.current = [];
    setDropTarget(null);
  }

  async function movePaths(paths: string[], dest: string) {
    const clean = topLevel(paths.filter((path) => (
      !MANAGED_ROOTS.has(path)
      && path !== dest
      && !dest.startsWith(`${path}/`)
      && parentPath(path) !== dest
    )));
    if (!clean.length) return;
    const failed: string[] = [];
    for (const path of clean) {
      try {
        await workspace.rename(scope, path, joinPath(dest, leafName(path)));
      } catch {
        failed.push(leafName(path));
      }
    }
    await treeQuery.refetch();
    setSelected(new Set());
    if (failed.length) {
      toast.warning(`已移动 ${clean.length - failed.length} 项，${failed.length} 项失败：${failed.join("、")}`);
    } else {
      toast.success(`已移动 ${clean.length} 项到 ${dest || "工作区根目录"}`);
    }
  }

  function dropOn(event: ReactDragEvent, dest: string) {
    event.preventDefault();
    event.stopPropagation();
    const paths = dragPaths.current;
    endDrag();
    if (paths.length) void movePaths(paths, dest);
  }

  async function batchDelete() {
    const paths = topLevel([...selected].filter((path) => !MANAGED_ROOTS.has(path)));
    setBatchBusy(true);
    const results = await Promise.allSettled(
      paths.map((path) => workspace.deleteFile(scope, path)),
    );
    const failed = results.filter((result) => result.status === "rejected").length;
    await treeQuery.refetch();
    setSelected(new Set());
    setBatchDeleteOpen(false);
    setBatchBusy(false);
    if (failed) {
      toast.warning(`已删除 ${paths.length - failed} 项，${failed} 项失败`);
    } else {
      toast.success(`已删除 ${paths.length} 项`);
    }
  }

  async function upload(file: File) {
    setUploading(true);
    toast.clear();
    try {
      await workspace.upload(
        scope, file.name, await readBase64(file), file.type, dirPath,
      );
      await treeQuery.refetch();
      setExpanded((prev) => new Set(prev).add(dirPath));
      toast.success(`已上传 ${file.name} 到 ${dirPath || "工作区根目录"}`);
    } catch (cause) {
      toast.error(cause instanceof Error ? `上传失败：${cause.message}` : "上传失败");
    } finally {
      setUploading(false);
      if (fileInput.current) fileInput.current.value = "";
    }
  }

  async function createFolder() {
    const name = folderName.trim();
    if (!name) return;
    setFolderBusy(true);
    toast.clear();
    try {
      const path = joinPath(dirPath, name);
      await workspace.createFolder(scope, path);
      await treeQuery.refetch();
      setFolderOpen(false);
      setFolderName("");
      selectDir(path);
      toast.success(`已创建文件夹 ${name}`);
    } catch (cause) {
      toast.error(cause instanceof Error ? `新建失败：${cause.message}` : "新建失败");
    } finally {
      setFolderBusy(false);
    }
  }

  async function renameEntry() {
    if (!renameTarget) return;
    const name = renameValue.trim();
    if (!name || name === leafName(renameTarget.path)) {
      setRenameTarget(null);
      return;
    }
    setRenameBusy(true);
    toast.clear();
    try {
      const next = joinPath(parentPath(renameTarget.path), name);
      await workspace.rename(scope, renameTarget.path, next);
      await treeQuery.refetch();
      setRenameTarget(null);
      toast.success(`已重命名为 ${name}`);
    } catch (cause) {
      toast.error(cause instanceof Error ? `重命名失败：${cause.message}` : "重命名失败");
    } finally {
      setRenameBusy(false);
    }
  }

  async function deleteEntry() {
    if (!deleteTarget) return;
    setDeleteBusy(true);
    toast.clear();
    try {
      await workspace.deleteFile(scope, deleteTarget.path);
      await treeQuery.refetch();
      if (preview === deleteTarget.path
        || preview?.startsWith(`${deleteTarget.path}/`)) {
        setPreview(null);
      }
      if (dirPath === deleteTarget.path) setDirPath(parentPath(deleteTarget.path));
      setDeleteTarget(null);
      toast.success(`已删除 ${deleteTarget.name}`);
    } catch (cause) {
      toast.error(cause instanceof Error ? `删除失败：${cause.message}` : "删除失败");
    } finally {
      setDeleteBusy(false);
    }
  }

  async function tidy() {
    setTidyBusy(true);
    try {
      const result = await workspace.tidyRoot(scope);
      await treeQuery.refetch();
      setDirPath("");
      setPreview(null);
      if (result.moved.length) {
        toast.success(`已整理 ${result.moved.length} 个文件到 outputs/`);
      } else {
        toast.info("根目录没有需要整理的文件");
      }
      setTidyOpen(false);
    } catch (cause) {
      toast.error(cause instanceof Error ? `整理失败：${cause.message}` : "整理失败");
    } finally {
      setTidyBusy(false);
    }
  }

  const treeRows = (() => {
    function render(nodes: WorkspaceEntry[], depth: number): ReactNode {
      return sorted(nodes).map((item) => {
        const open = expanded.has(item.path);
        return (
          <div key={item.path}>
            <div
              className={`${styles.treeRow} ${
                dirPath === item.path && item.type === "dir" ? styles.treeRowOn : ""
              } ${dropTarget === item.path ? styles.dropOn : ""}`}
              style={{ paddingLeft: 8 + depth * 14 }}
              draggable={canWrite && !isManagedRoot(item)}
              onDragStart={(event) => startDrag(event, item)}
              onDragEnd={endDrag}
              onDragOver={item.type === "dir"
                ? (event) => overDir(event, item.path)
                : undefined}
              onDragLeave={() => setDropTarget((prev) => (
                prev === item.path ? null : prev
              ))}
              onDrop={item.type === "dir"
                ? (event) => dropOn(event, item.path)
                : undefined}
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
                    onClick={() => openFile(item.path)}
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
  })();

  const content = (
    <>
      <div className={styles.layout}>
        <aside className={styles.rail} aria-label="工作区目录树">
          <button
            type="button"
            className={`${styles.treeRow} ${styles.treeRoot} ${
              dirPath === "" ? styles.treeRowOn : ""
            } ${dropTarget === "" ? styles.dropOn : ""}`}
            onClick={() => selectDir("")}
            onDragOver={(event) => overDir(event, "")}
            onDragLeave={() => setDropTarget((prev) => (prev === "" ? null : prev))}
            onDrop={(event) => dropOn(event, "")}
          >
            <svg className={styles.folderIcon} viewBox="0 0 24 24">
              <path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z" />
            </svg>
            <span>工作区</span>
          </button>
          <div className={styles.treeScroll} data-testid="workspace-tree">
            {docs.length ? (
              <div className={styles.docGroup} data-testid="workspace-doc-group">
                <div className={styles.docGroupHead}>文档</div>
                {docs.map((item) => (
                  <button
                    key={item.name}
                    type="button"
                    className={`${styles.treeRow} ${styles.docRow} ${
                      doc?.name === item.name ? styles.treeRowOn : ""
                    }`}
                    data-testid="workspace-doc"
                    title={`${item.title} · ${SOURCE_LABELS[item.source]}`}
                    onClick={() => openDoc(item)}
                  >
                    <svg className={`${styles.fileIcon} ${styles.fileMd}`} viewBox="0 0 24 24">
                      <path d="M6 2h8l4 4v16H6zM14 2v4h4" />
                    </svg>
                    <span>{item.name}</span>
                  </button>
                ))}
              </div>
            ) : null}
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
          ) : doc ? (
            <div className={styles.docPane} data-testid="workspace-doc-view">
              <div className={styles.crumb}>
                <button
                  type="button"
                  className={styles.crumbBtn}
                  onClick={() => selectDir("")}
                >
                  工作区
                </button>
                <span className={styles.crumbSep}>/</span>
                <span className={styles.crumbBtn}>文档</span>
                <span className={styles.crumbSep}>/</span>
                <span className={styles.crumbFile}>{doc.name}</span>
              </div>
              <div className={styles.docHead}>
                <div className={styles.docTitle}>
                  <b>{doc.title}</b>
                  <code>{doc.name}</code>
                  <span className={`${styles.docBadge} ${
                    doc.source === "unavailable" ? styles.docBadgeMuted : ""
                  }`}>
                    {SOURCE_LABELS[doc.source]}
                  </span>
                </div>
                <span className={styles.spacer} />
                <div className={styles.docToggle}>
                  <button
                    type="button"
                    className={!docSource ? styles.docToggleOn : undefined}
                    data-testid="workspace-doc-preview-tab"
                    onClick={() => setDocSource(false)}
                  >
                    预览
                  </button>
                  <button
                    type="button"
                    className={docSource ? styles.docToggleOn : undefined}
                    data-testid="workspace-doc-source-tab"
                    onClick={() => setDocSource(true)}
                  >
                    源码
                  </button>
                </div>
                {doc.editable && doc.editPath ? (
                  <Link to={doc.editPath}>
                    <Button size="sm" variant="outline">去编辑</Button>
                  </Link>
                ) : (
                  <span className={styles.docReadOnly}>只读</span>
                )}
              </div>
              <p className={styles.docNote}>
                只读投影：内容来自{SOURCE_LABELS[doc.source]}，修改请在来源页面完成。
              </p>
              {docSource ? (
                <pre className={styles.source} data-testid="workspace-doc-source">
                  {doc.content}
                </pre>
              ) : (
                <div className={styles.docPreview} data-testid="workspace-doc-preview">
                  <MarkdownView content={doc.content} compact />
                </div>
              )}
            </div>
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
                    <Button
                      size="sm"
                      variant="outline"
                      data-testid="workspace-folder-new"
                      onClick={() => {
                        setFolderName("");
                        setFolderOpen(true);
                      }}
                    >
                      新建文件夹
                    </Button>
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
              {selected.size ? (
                <div className={styles.selectionBar} data-testid="workspace-selection">
                  <span>已选 {selected.size} 项 · 可拖到文件夹批量移动</span>
                  <span className={styles.spacer} />
                  <Button
                    size="sm"
                    variant="ghost"
                    onClick={() => setSelected(new Set())}
                  >
                    取消选择
                  </Button>
                  <Button
                    size="sm"
                    variant="danger"
                    data-testid="workspace-batch-delete"
                    onClick={() => setBatchDeleteOpen(true)}
                  >
                    删除所选
                  </Button>
                </div>
              ) : null}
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
                      onClick={() => openFile(item.path)}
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
                      <th className={styles.selectCol}>
                        <input
                          type="checkbox"
                          aria-label="全选"
                          checked={allSelected}
                          disabled={!selectablePaths.length}
                          onChange={toggleAll}
                        />
                      </th>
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
                        className={`${styles.row} ${
                          dropTarget === item.path ? styles.dropOn : ""
                        }`}
                        data-testid="workspace-table-row"
                        draggable={canWrite && !isManagedRoot(item)}
                        onDragStart={(event) => startDrag(event, item)}
                        onDragEnd={endDrag}
                        onDragOver={item.type === "dir"
                          ? (event) => overDir(event, item.path)
                          : undefined}
                        onDragLeave={() => setDropTarget((prev) => (
                          prev === item.path ? null : prev
                        ))}
                        onDrop={item.type === "dir"
                          ? (event) => dropOn(event, item.path)
                          : undefined}
                        onDoubleClick={() => {
                          if (item.type === "dir") selectDir(item.path);
                          else openFile(item.path);
                        }}
                      >
                        <td className={styles.selectCol}>
                          {!isManagedRoot(item) ? (
                            <input
                              type="checkbox"
                              aria-label={`选择 ${labelOf(item)}`}
                              checked={selected.has(item.path)}
                              onClick={(event) => event.stopPropagation()}
                              onChange={() => toggleSelected(item.path)}
                            />
                          ) : null}
                        </td>
                        <td>
                          <button
                            type="button"
                            className={styles.nameBtn}
                            title={item.path}
                            onClick={() => {
                              if (item.type === "dir") selectDir(item.path);
                              else openFile(item.path);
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
                              onClick={() => openFile(item.path)}
                            >
                              <svg viewBox="0 0 24 24">
                                <path d="M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7S2 12 2 12z" />
                                <circle cx="12" cy="12" r="3" />
                              </svg>
                            </button>
                          ) : null}
                          {canWrite && !isManagedRoot(item) ? (
                            <>
                              <button
                                type="button"
                                className={styles.rowAction}
                                title="重命名"
                                aria-label={`重命名 ${labelOf(item)}`}
                                data-testid="workspace-row-rename"
                                onClick={() => {
                                  setRenameValue(leafName(item.path));
                                  setRenameTarget(item);
                                }}
                              >
                                <svg viewBox="0 0 24 24">
                                  <path d="M4 20h4L19 9l-4-4L4 16zM14 6l4 4" />
                                </svg>
                              </button>
                              <button
                                type="button"
                                className={`${styles.rowAction} ${styles.rowDanger}`}
                                title="删除"
                                aria-label={`删除 ${labelOf(item)}`}
                                data-testid="workspace-row-delete"
                                onClick={() => setDeleteTarget(item)}
                              >
                                <svg viewBox="0 0 24 24">
                                  <path d="M4 7h16M9 7V4h6v3M6 7l1 14h10l1-14M10 11v6M14 11v6" />
                                </svg>
                              </button>
                            </>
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

      <Dialog
        open={folderOpen}
        onOpenChange={setFolderOpen}
        title="新建文件夹"
        width={400}
        align="top"
        footer={(
          <>
            <Button variant="secondary" onClick={() => setFolderOpen(false)}>取消</Button>
            <Button
              data-testid="workspace-folder-save"
              loading={folderBusy}
              disabled={!folderName.trim()}
              onClick={() => void createFolder()}
            >
              创建
            </Button>
          </>
        )}
      >
        <label className={styles.field}>
          文件夹名称
          <input
            autoFocus
            data-testid="workspace-folder-name"
            value={folderName}
            placeholder="项目资料"
            onChange={(event) => setFolderName(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === "Enter") void createFolder();
            }}
          />
        </label>
        <p className={styles.dialogText}>
          将创建在 {dirPath || "工作区根目录"} 下。
        </p>
      </Dialog>

      <Dialog
        open={renameTarget !== null}
        onOpenChange={(open) => {
          if (!open) setRenameTarget(null);
        }}
        title="重命名"
        width={400}
        align="top"
        footer={(
          <>
            <Button variant="secondary" onClick={() => setRenameTarget(null)}>取消</Button>
            <Button
              data-testid="workspace-rename-save"
              loading={renameBusy}
              disabled={!renameValue.trim()}
              onClick={() => void renameEntry()}
            >
              保存
            </Button>
          </>
        )}
      >
        <label className={styles.field}>
          名称
          <input
            autoFocus
            data-testid="workspace-rename-name"
            value={renameValue}
            onChange={(event) => setRenameValue(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === "Enter") void renameEntry();
            }}
          />
        </label>
      </Dialog>

      <Dialog
        open={batchDeleteOpen}
        onOpenChange={setBatchDeleteOpen}
        title={`删除 ${selected.size} 项？`}
        width={420}
        align="top"
        footer={(
          <>
            <Button variant="secondary" onClick={() => setBatchDeleteOpen(false)}>
              取消
            </Button>
            <Button
              variant="danger"
              data-testid="workspace-batch-delete-confirm"
              loading={batchBusy}
              onClick={() => void batchDelete()}
            >
              删除
            </Button>
          </>
        )}
      >
        <p className={styles.dialogText}>
          选中的文件与文件夹会一并删除；文件夹内的内容不可恢复。
        </p>
      </Dialog>

      <Dialog
        open={deleteTarget !== null}
        onOpenChange={(open) => {
          if (!open) setDeleteTarget(null);
        }}
        title={`删除${deleteTarget?.type === "dir" ? "文件夹" : "文件"}？`}
        width={400}
        align="top"
        footer={(
          <>
            <Button variant="secondary" onClick={() => setDeleteTarget(null)}>取消</Button>
            <Button
              variant="danger"
              data-testid="workspace-delete-confirm"
              loading={deleteBusy}
              onClick={() => void deleteEntry()}
            >
              删除
            </Button>
          </>
        )}
      >
        <p className={styles.dialogText}>
          删除「{deleteTarget?.name}」
          {deleteTarget?.type === "dir" ? "及其中的全部内容" : ""}；此操作不可撤销。
        </p>
      </Dialog>
    </>
  );

  if (onClose && modal) {
    return <div className={styles.modalBody}>{content}</div>;
  }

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
