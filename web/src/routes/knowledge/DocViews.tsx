import { Button, StatusTag } from "@/components/ui";
import type { KnowledgeDocRow } from "@/lib/api/wire";
import { getLocale } from "@/lib/i18n";
import { knowledgeText, useKnowledgeT } from "@/lib/knowledgeI18n";
import styles from "./DocViews.module.css";

export type DocView = "card" | "table";

export interface DocViewsProps {
  docs: readonly KnowledgeDocRow[];
  view: DocView;
  selected: Set<string>;
  canWrite: boolean;
  onSelect: (docId: string, checked: boolean) => void;
  onSelectAll: (checked: boolean) => void;
  onPreview: (docId: string) => void;
  onReindex: (doc: KnowledgeDocRow) => void;
  onDelete: (doc: KnowledgeDocRow) => void;
}

function statusLabel(status: string): string {
  if (status === "ready") return knowledgeText("已就绪");
  if (status === "processing") return knowledgeText("处理中");
  if (status === "queued") return knowledgeText("排队中");
  if (status === "failed") return knowledgeText("失败");
  return status;
}

function extOf(filename: string): string {
  const index = filename.lastIndexOf(".");
  return index >= 0 ? filename.slice(index + 1).toUpperCase() : "DOC";
}

function statusTone(status: string): "green" | "red" | "amber" {
  if (status === "ready") return "green";
  if (status === "failed") return "red";
  return "amber";
}

function DocActions({
  doc,
  canWrite,
  onPreview,
  onReindex,
  onDelete,
}: Pick<DocViewsProps, "canWrite" | "onPreview" | "onReindex" | "onDelete"> & {
  doc: KnowledgeDocRow;
}) {
  const ct = useKnowledgeT();
  return (
    <div className={styles.actions}>
      <Button size="sm" variant="ghost" data-testid="doc-preview" onClick={() => onPreview(doc.docId)}>
        {ct("预览")}
      </Button>
      <Button size="sm" variant="ghost" data-testid="doc-reindex" disabled={!canWrite} onClick={() => onReindex(doc)}>
        {ct("重建")}
      </Button>
      <Button size="sm" variant="ghost" disabled={!canWrite} onClick={() => onDelete(doc)}>
        {ct("删除")}
      </Button>
    </div>
  );
}

export function DocViews(props: DocViewsProps) {
  const ct = useKnowledgeT();
  const locale = getLocale() === "en-US" ? "en-US" : "zh-CN";
  const { docs, view, selected, canWrite, onSelect, onSelectAll } = props;
  const allSelected = docs.length > 0 && selected.size === docs.length;

  if (view === "card") {
    return (
      <div className={styles.cards} data-testid="doc-cards">
        {docs.map((doc) => (
          <article key={doc.docId} className={styles.card} data-testid="doc-card">
            <div className={styles.cardHead}>
              <span className={styles.ext} aria-hidden="true">{extOf(doc.filename)}</span>
              <span className={styles.title} title={doc.filename}>{doc.filename}</span>
              <StatusTag tone={statusTone(doc.status)}>{statusLabel(doc.status)}</StatusTag>
            </div>
            <div className={styles.meta}>
              <span>{ct("{n} 切片", { n: doc.chunkCount })}</span>
              <span>·</span>
              <span>{new Date(doc.createdAt * 1000).toLocaleDateString(locale)}</span>
            </div>
            <DocActions {...props} doc={doc} />
          </article>
        ))}
      </div>
    );
  }

  return (
    <div className={styles.tableWrap}>
      <table className={styles.table}>
        <thead>
          <tr>
            <th style={{ width: 32 }}>
              <input
                type="checkbox"
                aria-label={ct("全选文档")}
                checked={allSelected}
                disabled={!canWrite}
                onChange={(event) => onSelectAll(event.target.checked)}
              />
            </th>
            <th>{ct("文件名")}</th>
            <th>{ct("状态")}</th>
            <th>{ct("分块")}</th>
            <th>{ct("上传时间")}</th>
            <th style={{ width: 180 }}>{ct("操作")}</th>
          </tr>
        </thead>
        <tbody>
          {docs.map((doc) => (
            <tr key={doc.docId} className={selected.has(doc.docId) ? styles.rowSelected : ""}>
              <td>
                <input
                  type="checkbox"
                  data-testid="doc-checkbox"
                  aria-label={ct("选择 {name}", { name: doc.filename })}
                  checked={selected.has(doc.docId)}
                  disabled={!canWrite}
                  onChange={(event) => onSelect(doc.docId, event.target.checked)}
                />
              </td>
              <td className={styles.mono}>{doc.filename}</td>
              <td>
                <StatusTag tone={statusTone(doc.status)}>{statusLabel(doc.status)}</StatusTag>
              </td>
              <td>{doc.chunkCount}</td>
              <td className={styles.muted}>
                {new Date(doc.createdAt * 1000).toLocaleString(locale)}
              </td>
              <td><DocActions {...props} doc={doc} /></td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
