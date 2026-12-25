import { Button } from "@/components/ui";
import type {
  KnowledgeBaseRow, KnowledgeRetrievalCheck, KnowledgeSearchResult,
  KnowledgeVectorBackend,
} from "@/lib/api/wire";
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
  const localHash = embeddingConfigured && (
    embeddingStrategy === "local-hash" || embeddingSemantic === false
  );
  const ready = embeddingConfigured && prerequisitesOk;
  const failedChecks = checks.filter((check) => !check.ok);
  const denseLabel = `dense（embedding 向量${
    localHash ? " · local-hash 非语义" : ""
  }）${embeddingConfigured ? (ready ? "" : " · 前置未就绪") : " · 未配置"}`;
  const hybridLabel = `hybrid（BM25 + 向量 RRF${
    localHash ? " · local-hash 非语义" : ""
  }）${embeddingConfigured ? (ready ? "" : " · 前置未就绪") : " · 未配置"}`;
  const denseTitle = !embeddingConfigured
    ? "需先在模型配置中启用 embedding 服务"
    : !ready
      ? `前置条件未就绪：${failedChecks.map((check) => check.detail).join("；")}`
      : localHash
        ? "本地 token 哈希向量（local-hash，非语义）"
        : "语义 embedding 向量检索（sqlite-vec）";
  const hybridTitle = !embeddingConfigured
    ? "需先在模型配置中启用 embedding 服务"
    : !ready
      ? `前置条件未就绪：${failedChecks.map((check) => check.detail).join("；")}`
      : localHash
        ? "BM25 + 本地 token 哈希向量 RRF（local-hash，非语义）"
        : "BM25 + 语义向量 RRF 融合（sqlite-vec）";
  return (
    <div className={styles.retrieval}>
      <form className={styles.searchRow} onSubmit={onSearch}>
        <input
          data-testid="kb-query"
          placeholder="用一句话提问，例如：备份保留几份"
          value={query}
          onChange={(event) => onQuery(event.target.value)}
        />
        <select
          aria-label="检索模式"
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
          检索
        </Button>
      </form>

      {checks.length > 0 ? (
        <div className={styles.retrievalGate} data-testid="kb-retrieval-gate">
          <span className={ready ? styles.gateOk : styles.gateWarn}>
            {ready ? "语义检索前置已就绪" : featureEnabled ? "语义检索前置未就绪" : "语义检索未开启"}
          </span>
          {vectorBackend ? (
            <span className={styles.pipeChip} data-testid="kb-vector-backend-info">
              {vectorBackend.engine}
              {vectorBackend.version ? ` ${vectorBackend.version}` : ""}
              {vectorBackend.available ? "" : " · 不可用"}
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
          当前 embedding 为本地 token 哈希（local-hash，非语义），只做词面重叠，不具备语义理解；
          dense / hybrid 检索结果仅供参考，建议接入远程语义 embedding 服务。
        </div>
      ) : null}

      {result ? (
        <div className={styles.pipeline} data-testid="kb-pipeline">
          <span className={styles.pipeChip}>top-k {result.hits.length}</span>
          <span className={styles.pipeChip}>
            候选 {result.candidateCount ?? active.chunkCount} chunks
          </span>
          <span className={styles.pipeChip} data-testid="kb-acl-filtered">
            ACL 过滤 {result.aclFiltered ?? 0}
          </span>
          <span className={styles.pipeChip}>
            {result.mode === "hybrid"
              ? `hybrid · RRF${
                result.embedding?.strategy === "local-hash" ? " · local-hash（非语义）" : ""
              }`
              : result.mode === "embedding"
                ? `dense · ${result.embedding?.provider ?? "embedding"}${
                  result.embedding?.strategy === "local-hash" ? " · local-hash（非语义）" : ""
                }`
                : "lexical · BM25"}
          </span>
          {result.mode === "hybrid" && result.embedding?.semantic === false ? (
            <span className={`${styles.pipeChip} ${styles.pipeRed}`}>
              embedding 非语义
            </span>
          ) : null}
          {result.mode === "hybrid" && result.components ? (
            <span className={styles.pipeChip}>
              lexical {result.components.lexical} / embedding {result.components.embedding}
            </span>
          ) : null}
          {result.vectorBackend ? (
            <span className={styles.pipeChip}>
              向量索引 {result.vectorBackend}
            </span>
          ) : null}
          {result.fallback ? (
            <span className={`${styles.pipeChip} ${styles.pipeRed}`}>
              降级：{result.fallback === "embedding_not_configured" ? "embedding 未配置" : "embedding 调用失败"}
            </span>
          ) : null}
          {(result.latencyMs ?? latencyMs) !== null ? (
            <span className={`${styles.pipeChip} ${styles.pipeGreen}`} data-testid="kb-latency">
              {result.latencyMs ?? latencyMs}ms
            </span>
          ) : null}
          <span className={styles.spacer} />
          {result.status === "ok" ? (
            <span className={`${styles.pipeChip} ${styles.pipeGreen}`}>命中</span>
          ) : (
            <span className={`${styles.pipeChip} ${styles.pipeRed}`}>
              {result.status === "abstain" ? "无命中 · 分数低于阈值" : result.status}
            </span>
          )}
        </div>
      ) : null}

      {result ? result.status === "abstain" ? (
        <div className={styles.abstain} data-testid="kb-abstain">
          {result.reason ?? "知识库中没有找到依据"}
          <div className={styles.abstainSub}>
            不是"没有文档"：当前库 {active.docCount} 文档 / {active.chunkCount} 切片；
            分数低于置信阈值时宁可弃答。
          </div>
        </div>
      ) : (
        result.hits.map((hit, index) => (
          <div key={hit.chunkId} className={styles.hit} data-testid="kb-hit">
            <div className={styles.hitHead}>
              <span className={styles.rank}>#{index + 1}</span>
              <b>{hit.doc}</b>
              <span>{hit.heading || "正文"}</span>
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
