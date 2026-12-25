import { useState } from "react";
import { Button } from "@/components/ui";
import { useEvalKb } from "@/features/knowledge/api";
import type {
  KnowledgeEvalCaseRequest,
  KnowledgeEvalRequest,
  KnowledgeEvalResult,
} from "@/lib/api/wire";
import { knowledgeText, useKnowledgeT } from "@/lib/knowledgeI18n";
import styles from "./KnowledgeEvalPanel.module.css";

export interface ParsedGoldenLines {
  cases: KnowledgeEvalCaseRequest[];
  errors: string[];
}

/** Parse "问题 => 期望片段" lines (also accepts tab or pipe separators). */
export function parseGoldenLines(text: string): ParsedGoldenLines {
  const cases: KnowledgeEvalCaseRequest[] = [];
  const errors: string[] = [];
  const lines = text.split(/\r?\n/);
  lines.forEach((raw, index) => {
    const line = raw.trim();
    if (!line || line.startsWith("#")) return;
    const parts = line.split(/\s*(?:=>|\t|\|)\s*/, 2);
    const query = (parts[0] ?? "").trim();
    const expected = (parts[1] ?? "").trim();
    if (!query || !expected) {
      errors.push(knowledgeText("第 {n} 行需要「问题 => 期望片段」", { n: index + 1 }));
      return;
    }
    cases.push({ query, expected });
  });
  return { cases, errors };
}

function pct(value: number): string {
  return `${Math.round(value * 100)}%`;
}

/** Golden-set evaluation panel for the retrieval debug tab (KB-010). */
export function KnowledgeEvalPanel({
  kbId,
  mode,
  disabled = false,
}: {
  kbId: string;
  mode: NonNullable<KnowledgeEvalRequest["mode"]>;
  disabled?: boolean;
}) {
  const ct = useKnowledgeT();
  const evaluate = useEvalKb(kbId);
  const [lines, setLines] = useState("");
  const [result, setResult] = useState<KnowledgeEvalResult | null>(null);
  const [error, setError] = useState<string | null>(null);

  async function runEval() {
    setError(null);
    const parsed = parseGoldenLines(lines);
    if (parsed.errors.length > 0) {
      setError(parsed.errors.join("；"));
      return;
    }
    if (parsed.cases.length === 0) {
      setError(ct("请至少输入一条黄金集（问题 => 期望片段）"));
      return;
    }
    try {
      const evaluated = await evaluate.mutateAsync({
        cases: parsed.cases,
        topK: 5,
        mode,
      });
      setResult(evaluated);
    } catch (err) {
      setError(err instanceof Error ? err.message : ct("评测失败"));
    }
  }

  return (
    <section className={styles.root} data-testid="kb-eval-panel">
      <div className={styles.head}>
        <div>
          <b>{ct("黄金集评测")}</b>
          <span>{ct("每行一条「问题 => 期望片段」，报告 recall@5 / MRR / faithfulness。")}</span>
        </div>
      </div>
      <textarea
        className={styles.input}
        data-testid="kb-eval-cases"
        rows={4}
        placeholder={ct("备份保留多少份 => 七份\n升级前先跑什么命令 => migrate")}
        value={lines}
        disabled={disabled || evaluate.isPending}
        onChange={(event) => setLines(event.target.value)}
      />
      <div className={styles.actions}>
        <Button
          size="sm"
          data-testid="kb-eval-run"
          loading={evaluate.isPending}
          disabled={disabled || !lines.trim()}
          onClick={() => void runEval()}
        >
          {ct("运行评测")}
        </Button>
        {error ? (
          <span className={styles.error} role="alert" data-testid="kb-eval-error">
            {error}
          </span>
        ) : null}
      </div>
      {result ? (
        <div className={styles.result} data-testid="kb-eval-result">
          <div className={styles.metrics}>
            <span data-testid="kb-eval-recall">
              recall@{result.k} <b>{pct(result.recallAtK)}</b>
            </span>
            <span data-testid="kb-eval-mrr">
              MRR <b>{result.mrr.toFixed(2)}</b>
            </span>
            <span data-testid="kb-eval-faithfulness">
              faithfulness <b>{pct(result.faithfulness)}</b>
            </span>
            <span
              className={result.passed ? styles.pass : styles.fail}
              data-testid="kb-eval-verdict"
            >
              {result.passed ? ct("达标") : ct("未达标")}
            </span>
            <span className={styles.meta}>
              {ct("{n} 条", { n: result.total })} · {result.mode} · {result.latencyMs}ms
            </span>
          </div>
          <ul className={styles.cases}>
            {result.cases.map((item) => (
              <li key={item.query} className={item.recall ? styles.hit : styles.miss}>
                <span>{item.recall ? `#${item.rank}` : ct("未命中")}</span>
                <b>{item.query}</b>
                <small>{item.expected}</small>
              </li>
            ))}
          </ul>
        </div>
      ) : null}
    </section>
  );
}
