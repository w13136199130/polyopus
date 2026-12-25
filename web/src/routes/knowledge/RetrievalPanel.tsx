import { Button } from "@/components/ui";
import type {
  KnowledgeBaseRow, KnowledgeRetrievalCheck, KnowledgeSearchResult,
  KnowledgeVectorBackend,
} from "@/lib/api/wire";
import { useKnowledgeT } from "@/lib/knowledgeI18n";
import styles from "./KnowledgePage.module.css";

export interface RetrievalPanelProps {
  active: KnowledgeBaseRow;
  query: string;
  onQuery: (value: string) => void;
  mode: string;
  onMode: (value: string) => void;
  embeddingConfigured?: boolean;
  embeddingStrategy?: string | null;
  embeddingSemantic?: boolean;
  featureEnabled?: boolean;
  prerequisitesOk?: boolean;
  checks?: KnowledgeRetrievalCheck[];
  vectorBackend?: KnowledgeVectorBackend;
  running: boolean;
  onSearch: (event: React.FormEvent) => void;
  result: KnowledgeSearchResult | null;
  latencyMs: number | null;
}

/** 检索测试 tab: lexical pipeline chips + ranked hits (knowledge-debug). */
export function RetrievalPanel({
  active,
  query,
  onQuery,
  mode,
  onMode,
  embeddingConfigured = false,
  embeddingStrategy = null,
  embeddingSemantic = true,
  featureEnabled = embeddingConfigured,
  prerequisitesOk = embeddingConfigured,
  checks = [],
  vectorBackend,
  running,
  onSearch,
  result,
  latencyMs,
}: RetrievalPanelProps) {
  const ct = useKnowledgeT();
  const localHash = embeddingConfigured && (
    embeddingStrategy === "local-hash" || embeddingSemantic === false
  );
  const ready = embeddingConfigured && prerequisitesOk;
  const failedChecks = checks.filter((check) => !check.ok);
  const denseLabel = ct("dense（embedding 向量{suffix}）{status}", {
    suffix: localHash ? ct(" · local-hash 非语义") : "",
    status: embeddingConfigured ? (ready ? "" : ct(" · 前置未就绪")) : ct(" · 未配置"),
  });
  const hybridLabel = ct("hybrid（BM25 + 向量 RRF{suffix}）{status}", {
    suffix: localHash ? ct(" · local-hash 非语义") : "",
    status: embeddingConfigured ? (ready ? "" : ct(" · 前置未就绪")) : ct(" · 未配置"),
  });
  const failedText = failedChecks.map((check) => check.detail).join(ct("；"));
  const denseTitle = !embeddingConfigured
    ? ct("需先在模型配置中启用 embedding 服务")
    : !ready
      ? ct("前置条件未就绪：{list}", { list: failedText })
      : localHash
        ? ct("本地 token 哈希向量（local-hash，非语义）")
        : ct("语义 embedding 向量检索（sqlite-vec）");
  const hybridTitle = !embeddingConfigured
    ? ct("需先在模型配置中启用 embedding 服务")
    : !ready
      ? ct("前置条件未就绪：{list}", { list: failedText })
      : localHash
        ? ct("BM25 + 本地 token 哈希向量 RRF（local-hash，非语义）")
        : ct("BM25 + 语义向量 RRF 融合（sqlite-vec）");
  return (
    <div className={styles.retrieval}>
      <form className={styles.searchRow} onSubmit={onSearch}>
        <input
          data-testid="kb-query"
          placeholder={ct("用一句话提问，例如：备份保留几份")}
          value={query}
          onChange={(event) => onQuery(event.target.value)}
        />
        <select
          aria-label={ct("检索模式")}
          data-testid="kb-mode"
          value={mode}
          onChange={(event) => onMode(event.target.value)}
          className={styles.modeSelect}
        >
          <option value="lexical">lexical（FTS5 · BM25）</option>
          <option
            value="dense"
            disabled={!ready}
            title={denseTitle}
          >
            {denseLabel}
          </option>
          <option
            value="hybrid"
            disabled={!ready}
            title={hybridTitle}
          >
            {hybridLabel}
          </option>
        </select>
        <Button type="submit" data-testid="kb-search" disabled={!query.trim()} loading={running}>
          {ct("检索")}
        </Button>
      </form>

      {checks.length > 0 ? (
        <div className={styles.retrievalGate} data-testid="kb-retrieval-gate">
          <span className={ready ? styles.gateOk : styles.gateWarn}>
            {ready ? ct("语义检索前置已就绪") : featureEnabled ? ct("语义检索前置未就绪") : ct("语义检索未开启")}
          </span>
          {vectorBackend ? (
            <span className={styles.pipeChip} data-testid="kb-vector-backend-info">
              {vectorBackend.engine}
              {vectorBackend.version ? ` ${vectorBackend.version}` : ""}
              {vectorBackend.available ? "" : ct(" · 不可用")}
            </span>
          ) : null}
          {checks.map((check) => (
            <span
              key={check.id}
              className={check.ok ? styles.pipeChip : `${styles.pipeChip} ${styles.pipeRed}`}
              data-testid={`kb-check-${check.id}`}
              title={check.detail}
            >
              {check.ok ? "✓" : "✗"} {check.id}
            </span>
          ))}
        </div>
      ) : null}

      {localHash ? (
        <div className={styles.localHashNote} data-testid="kb-local-hash-note">
          {ct("当前 embedding 为本地 token 哈希（local-hash，非语义），只做词面重叠，不具备语义理解；dense / hybrid 检索结果仅供参考，建议接入远程语义 embedding 服务。")}
        </div>
      ) : null}

      {result ? (
        <div className={styles.pipeline} data-testid="kb-pipeline">
          <span className={styles.pipeChip}>top-k {result.hits.length}</span>
          <span className={styles.pipeChip}>
            {ct("候选 {n} chunks", { n: result.candidateCount ?? active.chunkCount })}
          </span>
          <span className={styles.pipeChip} data-testid="kb-acl-filtered">
            {ct("ACL 过滤 {n}", { n: result.aclFiltered ?? 0 })}
          </span>
          <span className={styles.pipeChip}>
            {result.mode === "hybrid"
              ? ct("hybrid · RRF{suffix}", {
                suffix: result.embedding?.strategy === "local-hash"
                  ? ct(" · local-hash（非语义）") : "",
              })
              : result.mode === "embedding"
                ? ct("dense · {provider}{suffix}", {
                  provider: result.embedding?.provider ?? "embedding",
                  suffix: result.embedding?.strategy === "local-hash"
                    ? ct(" · local-hash（非语义）") : "",
                })
                : "lexical · BM25"}
          </span>
          {result.mode === "hybrid" && result.embedding?.semantic === false ? (
            <span className={`${styles.pipeChip} ${styles.pipeRed}`}>
              {ct("embedding 非语义")}
            </span>
          ) : null}
          {result.mode === "hybrid" && result.components ? (
            <span className={styles.pipeChip}>
              lexical {result.components.lexical} / embedding {result.components.embedding}
            </span>
          ) : null}
          {result.vectorBackend ? (
            <span className={styles.pipeChip}>
              {ct("向量索引 {backend}", { backend: result.vectorBackend })}
            </span>
          ) : null}
          {result.fallback ? (
            <span className={`${styles.pipeChip} ${styles.pipeRed}`}>
              {ct("降级：{reason}", {
                reason: result.fallback === "embedding_not_configured"
                  ? ct("embedding 未配置") : ct("embedding 调用失败"),
              })}
            </span>
          ) : null}
          {(result.latencyMs ?? latencyMs) !== null ? (
            <span className={`${styles.pipeChip} ${styles.pipeGreen}`} data-testid="kb-latency">
              {result.latencyMs ?? latencyMs}ms
            </span>
          ) : null}
          <span className={styles.spacer} />
          {result.status === "ok" ? (
            <span className={`${styles.pipeChip} ${styles.pipeGreen}`}>{ct("命中")}</span>
          ) : (
            <span className={`${styles.pipeChip} ${styles.pipeRed}`}>
              {result.status === "abstain" ? ct("无命中 · 分数低于阈值") : result.status}
            </span>
          )}
        </div>
      ) : null}

      {result ? result.status === "abstain" ? (
        <div className={styles.abstain} data-testid="kb-abstain">
          {result.reason ?? ct("知识库中没有找到依据")}
          <div className={styles.abstainSub}>
            {ct("不是\"没有文档\"：当前库 {docs} 文档 / {chunks} 切片；分数低于置信阈值时宁可弃答。", {
              docs: active.docCount, chunks: active.chunkCount,
            })}
          </div>
        </div>
      ) : (
        result.hits.map((hit, index) => (
          <div key={hit.chunkId} className={styles.hit} data-testid="kb-hit">
            <div className={styles.hitHead}>
              <span className={styles.rank}>#{index + 1}</span>
              <b>{hit.doc}</b>
              <span>{hit.heading || ct("正文")}</span>
              <span title={hit.chunkId}>chunk {hit.chunkId.slice(0, 8)}</span>
              <span>score {hit.score} · char {hit.span[0]}–{hit.span[1]}</span>
            </div>
            <p>{hit.content}</p>
            <div className={styles.hitBar}>
              <i style={{ width: `${Math.min(100, Math.max(0, Math.round(Math.abs(hit.score) * 8)))}%` }} />
            </div>
          </div>
        ))
      ) : null}
    </div>
  );
}
