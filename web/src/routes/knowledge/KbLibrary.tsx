import { Button, Empty, Loading } from "@/components/ui";
import type { KnowledgeBaseRow } from "@/lib/api/wire";
import { useKnowledgeT } from "@/lib/knowledgeI18n";
import styles from "./KbLibrary.module.css";

export interface KbLibraryProps {
  kbs: readonly KnowledgeBaseRow[];
  loading: boolean;
  activeId: string | null;
  canWrite: boolean;
  /** Current user id; only the owner can edit or delete a knowledge base. */
  userId: string;
  onSelect: (kbId: string) => void;
  onCreate: () => void;
  onEdit: (kb: KnowledgeBaseRow) => void;
  onDelete: (kb: KnowledgeBaseRow) => void;
  onExport: (kb: KnowledgeBaseRow) => void;
}

/** Knowledge library column: 264px card list + create button (docs/52 §9). */
export function KbLibrary({
  kbs,
  loading,
  activeId,
  canWrite,
  userId,
  onSelect,
  onCreate,
  onEdit,
  onDelete,
  onExport,
}: KbLibraryProps) {
  const ct = useKnowledgeT();
  return (
    <aside className={styles.side} aria-label={ct("知识库列表")}>
      <div className={styles.head}>
        <b>{ct("知识库")}</b>
        <span>{ct("{n} 个", { n: kbs.length })}</span>
      </div>

      <div className={styles.list}>
        {loading ? <Loading label={ct("载入知识库…")} /> : null}
        {!loading && kbs.length === 0 ? (
          <Empty title={ct("还没有知识库")} hint={ct("创建一个后上传 Markdown。")} />
        ) : null}
        {kbs.map((kb) => (
          <article
            key={kb.kbId}
            className={`${styles.card} ${kb.kbId === activeId ? styles.active : ""}`}
          >
            <button
              type="button"
              className={styles.main}
              data-testid="kb-select"
              onClick={() => onSelect(kb.kbId)}
            >
              <span className={styles.icon} aria-hidden="true">▤</span>
              <span className={styles.body}>
                <b className={styles.name}>{kb.name}</b>
                <span className={styles.desc}>{kb.description || ct("无描述")}</span>
                <span className={styles.meta}>
                  {ct("{docs} 个文档 · {chunks} 切片", {
                    docs: kb.docCount, chunks: kb.chunkCount,
                  })}
                  {kb.visibility === "tenant" || kb.visibility === "public"
                    ? ` · ${kb.ownerId === userId ? ct("已共享") : ct("共享只读")}`
                    : ""}
                </span>
              </span>
            </button>
            <details className={styles.menu}>
              <summary aria-label={ct("{name} 更多操作", { name: kb.name })} data-testid="kb-menu">⋯</summary>
              <div className={styles.menuPop}>
                <button type="button" disabled title={ct("添加到会话随 v1.1 接入")}>{ct("添加到会话")}</button>
                <button
                  type="button"
                  disabled={!canWrite || kb.ownerId !== userId}
                  onClick={() => onEdit(kb)}
                >
                  {ct("编辑知识库")}
                </button>
                <button type="button" onClick={() => onExport(kb)}>{ct("导出清单")}</button>
                <button
                  type="button"
                  className={styles.danger}
                  disabled={!canWrite || kb.ownerId !== userId}
                  onClick={() => onDelete(kb)}
                >
                  {ct("删除")}
                </button>
              </div>
            </details>
          </article>
        ))}
      </div>

      <Button
        size="sm"
        variant="outline"
        className={styles.create}
        data-testid="kb-new"
        disabled={!canWrite}
        onClick={onCreate}
      >
        ＋ {ct("新建知识库")}
      </Button>
    </aside>
  );
}
