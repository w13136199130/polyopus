/**
 * Citation jump (G-CHAT-04): the source passage behind a knowledge citation,
 * opened at the exact chunk the answer was grounded in.
 */

import { Link } from "react-router";
import { Drawer, Loading } from "@/components/ui";
import { useChatT } from "@/lib/chatI18n";
import { useCitationPreview } from "../api";
import {
  citationKnowledgeUrl, citationTarget, type Citation,
} from "../message-trace";
import styles from "./CitationSourceDrawer.module.css";

export function CitationSourceDrawer({
  citation, onClose,
}: {
  citation: Citation | null;
  onClose: () => void;
}) {
  const ct = useChatT();
  const target = citation ? citationTarget(citation) : null;
  const preview = useCitationPreview(target);
  const anchor = preview.data?.anchorChunkId ?? null;
  const where = citation
    ? [citation.kb, citation.doc, citation.heading].filter(Boolean).join(" › ")
    : "";
  const knowledgeUrl = citation ? citationKnowledgeUrl(citation) : null;

  return (
    <Drawer
      open={citation !== null}
      onOpenChange={(open) => { if (!open) onClose(); }}
      title={ct("引用原文")}
      description={where || undefined}
      width={640}
    >
      {preview.isLoading ? (
        <Loading label={ct("载入原文…")} />
      ) : preview.isError ? (
        <p className={styles.error} role="alert">
          {ct("原文暂时无法打开：文档可能已被删除，或你没有这个知识库的读取权限。")}
        </p>
      ) : preview.data?.chunks.length ? (
        <>
          <p className={styles.hint}>
            {anchor
              ? ct("回答时参考的片段已标出；下面是它在文档中的位置。")
              : ct("这个片段已不在文档里（文档可能被重新索引），以下显示文档开头。")}
          </p>
          {preview.data.chunks.map((chunk) => {
            const isAnchor = anchor !== null && chunk.chunkId === anchor;
            return (
              <div
                key={chunk.chunkId}
                className={`${styles.chunk} ${isAnchor ? styles.anchor : ""}`}
                data-testid={isAnchor ? "citation-anchor" : undefined}
              >
                <h4>
                  #{chunk.idx} {chunk.heading || ct("正文")}
                  {isAnchor ? <span className={styles.badge}>{ct("引用位置")}</span> : null}
                </h4>
                <pre>{chunk.content}</pre>
              </div>
            );
          })}
        </>
      ) : (
        <p className={styles.error} role="alert">{ct("这个文档没有可显示的内容。")}</p>
      )}
      {knowledgeUrl ? (
        <Link className={styles.link} to={knowledgeUrl} onClick={onClose}>
          {ct("在知识库中打开")}
        </Link>
      ) : null}
    </Drawer>
  );
}
