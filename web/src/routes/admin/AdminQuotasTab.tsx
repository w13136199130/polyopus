/** Admin → quotas: rule list plus the CAP-22b user × expert matrix. */
import { apiErrorMessage } from "@/lib/api/client";

import { useRef, useState } from "react";
import { Button, Empty, ErrorState, Loading } from "@/components/ui";
import { useCan } from "@/lib/auth/permissions";
import { adminOps } from "@/lib/api/endpoints";
import { adminUsersText, useAdminUsersT } from "@/lib/adminUsersI18n";
import {
  useBatchQuotas,
  useCreateQuota,
  useImportQuotaMatrix,
  useQuotaMatrix,
  useQuotas,
  useUpdateQuota,
} from "@/features/admin/api";
import styles from "./AdminConfig.module.css";

function messageOf(error: unknown): string {
  return apiErrorMessage(error);
}

function keyOf(userId: string, agentId: string): string {
  return `${userId}::${agentId}`;
}

function usageLabel(
  entry: { limit: number; used: number; window: string } | undefined,
): string {
  if (!entry) return "—";
  if (entry.limit === 0) return adminUsersText("禁止");
  return `${entry.used}/${entry.limit} · ${entry.window}`;
}

export function AdminQuotasTab({
  onNotice, onError,
}: {
  onNotice: (message: string) => void;
  onError: (message: string) => void;
}) {
  const ct = useAdminUsersT();
  const canWrite = useCan("admin:write");
  const query = useQuotas();
  const create = useCreateQuota();
  const update = useUpdateQuota();
  const [form, setForm] = useState({
    scope: "user", scopeId: "", subjectId: "", metric: "requests",
    window: "day", limit: "100",
  });
  const [editing, setEditing] = useState<{ quotaId: string; value: string } | null>(null);

  const [matrixInput, setMatrixInput] = useState("");
  const [matrixQuery, setMatrixQuery] = useState("");
  const [edits, setEdits] = useState<Record<string, string>>({});
  const fileRef = useRef<HTMLInputElement | null>(null);
  const matrix = useQuotaMatrix(matrixQuery);
  const batch = useBatchQuotas();
  const importCsv = useImportQuotaMatrix();

  const rows = query.data?.items ?? [];
  const matrixRows = matrix.data?.items ?? [];

  async function submitCreate(event: React.FormEvent) {
    event.preventDefault();
    onError("");
    try {
      const made = await create.mutateAsync({
        scope: form.scope,
        scopeId: form.scopeId.trim(),
        subjectId: form.scope === "user_agent" ? form.subjectId.trim() : "",
        metric: form.metric,
        window: form.window,
        limit: Number(form.limit) || 0,
      });
      onNotice(ct("已设置配额 {scope}/{scopeId} {metric}={limit}", {
        scope: made.scope, scopeId: made.scopeId,
        metric: made.metric, limit: made.limit,
      }));
      setForm({ ...form, scopeId: "", subjectId: "" });
    } catch (err) {
      onError(messageOf(err));
    }
  }

  async function saveLimit() {
    if (!editing) return;
    try {
      await update.mutateAsync({
        quotaId: editing.quotaId, limit: Number(editing.value) || 0,
      });
      onNotice(ct("已更新限额"));
      setEditing(null);
    } catch (err) {
      onError(messageOf(err));
    }
  }

  async function saveMatrix() {
    const items = Object.entries(edits).flatMap(([key, value]) => {
      const row = matrixRows.find(
        (item) => keyOf(item.userId, item.agentId) === key,
      );
      if (!row || value.trim() === "") return [];
      const limit = Number(value);
      if (!Number.isFinite(limit) || limit < 0) return [];
      return [{
        scope: "user_agent", scopeId: row.agentId, subjectId: row.userId,
        metric: "requests", limit,
        window: row.limits.requests?.window ?? "day",
      }];
    });
    if (items.length === 0) {
      onNotice(ct("没有可保存的修改。"));
      return;
    }
    try {
      const result = await batch.mutateAsync({ items });
      onNotice(ct("已保存 {n} 条用户×专家配额", { n: result.updated }));
      setEdits({});
    } catch (err) {
      onError(messageOf(err));
    }
  }

  async function explain(userId: string, agentId: string) {
    try {
      const result = await adminOps.explainQuota(userId, agentId);
      if (result.allowed) {
        onNotice(ct("当前允许调用该专家：未命中任何限额。"));
        return;
      }
      const hit = result.layers.find((layer) => layer.violated);
      onNotice(
        `${result.code ?? "QUOTA_EXCEEDED"}：`
        + `${hit?.scope ?? "-"}/${hit?.metric ?? "-"} `
        + `${hit?.used ?? 0}/${hit?.limit ?? 0}`,
      );
    } catch (err) {
      onError(messageOf(err));
    }
  }

  async function exportMatrix() {
    try {
      const data = await adminOps.exportQuotaMatrix(matrixQuery);
      const blob = new Blob([data.csv], { type: "text/csv;charset=utf-8" });
      const url = URL.createObjectURL(blob);
      const anchor = document.createElement("a");
      anchor.href = url;
      anchor.download = data.filename || "quota-matrix.csv";
      anchor.click();
      URL.revokeObjectURL(url);
    } catch (err) {
      onError(messageOf(err));
    }
  }

  async function importMatrix(event: React.ChangeEvent<HTMLInputElement>) {
    const file = event.target.files?.[0];
    event.target.value = "";
    if (!file) return;
    try {
      const result = await importCsv.mutateAsync(await file.text());
      onNotice(ct("CSV 导入：更新 {updated} 条，跳过 {skipped} 条", {
        updated: result.updated, skipped: result.skipped,
      }));
    } catch (err) {
      onError(messageOf(err));
    }
  }

  return (
    <section className={styles.panel}>
      <div className={styles.head}>
        <h2>{ct("三层配额")}</h2>
        <span>{ct("租户 / 用户 / 模型 × tokens / cost / requests；0 = 不限")}</span>
      </div>
      <form className={styles.filterForm} onSubmit={(event) => void submitCreate(event)}>
        <label>{ct("范围")}
          <select value={form.scope}
            onChange={(event) => setForm({ ...form, scope: event.target.value })}>
            <option value="tenant">tenant</option>
            <option value="user">user</option>
            <option value="model">model</option>
            <option value="user_agent">user_agent</option>
          </select>
        </label>
        <label>{ct("范围 ID")}
          <input
            data-testid="quota-scope-id"
            required
            placeholder={form.scope === "tenant" ? "default" : form.scope === "model" ? "deepseek-flash" : form.scope === "user_agent" ? "ag_…" : "us_…"}
            value={form.scopeId}
            onChange={(event) => setForm({ ...form, scopeId: event.target.value })}
          />
        </label>
        {form.scope === "user_agent" && (
          <label>{ct("用户 ID")}
            <input
              data-testid="quota-subject-id"
              required
              placeholder="us_…"
              value={form.subjectId}
              onChange={(event) => setForm({ ...form, subjectId: event.target.value })}
            />
          </label>
        )}
        <label>{ct("指标")}
          <select value={form.metric}
            onChange={(event) => setForm({ ...form, metric: event.target.value })}>
            <option value="requests">requests</option>
            <option value="tokens">tokens</option>
            <option value="cost">cost</option>
          </select>
        </label>
        <label>{ct("窗口")}
          <select value={form.window}
            onChange={(event) => setForm({ ...form, window: event.target.value })}>
            <option value="day">day</option>
            <option value="month">month</option>
            <option value="absolute">absolute</option>
          </select>
        </label>
        <label>{ct("限额")}
          <input
            data-testid="quota-limit"
            required
            type="number"
            min={0}
            value={form.limit}
            onChange={(event) => setForm({ ...form, limit: event.target.value })}
          />
        </label>
        <Button type="submit" size="sm" data-testid="quota-create"
          disabled={!canWrite || !form.scopeId.trim()}
          loading={create.isPending}>
          {ct("设置配额")}
        </Button>
      </form>

      {query.isLoading ? <Loading label={ct("载入配额…")} /> : query.isError ? (
        <ErrorState message={ct("配额加载失败")} onRetry={() => void query.refetch()} />
      ) : rows.length === 0 ? (
        <Empty title={ct("暂无配额")} hint={ct("上方设置第一条；未配置即不限制。")} />
      ) : (
        <div className={styles.tableWrap}>
          <table className={styles.table}>
            <thead>
              <tr>
                <th>{ct("范围")}</th><th>{ct("指标")}</th><th>{ct("窗口")}</th><th>{ct("限额")}</th><th style={{ width: 120 }} />
              </tr>
            </thead>
            <tbody>
              {rows.map((row) => (
                <tr key={row.quotaId} data-testid="quota-row">
                  <td className={styles.mono}>
                    {row.scope}/{row.scopeId}
                    {row.scope === "user_agent" ? ` · ${row.subjectId ?? ""}` : ""}
                  </td>
                  <td>{row.metric}</td>
                  <td className={styles.muted}>{row.window}</td>
                  <td>
                    {editing?.quotaId === row.quotaId ? (
                      <input
                        className={styles.limitInput}
                        data-testid="quota-limit-edit"
                        type="number"
                        min={0}
                        value={editing.value}
                        onChange={(event) =>
                          setEditing({ quotaId: row.quotaId, value: event.target.value })}
                      />
                    ) : (
                      <span className={styles.mono}>
                        {row.limit === 0
                          ? (row.scope === "user_agent" ? ct("禁止") : ct("不限"))
                          : row.limit}
                      </span>
                    )}
                  </td>
                  <td>
                    <div className={styles.rowActions}>
                      {editing?.quotaId === row.quotaId ? (
                        <>
                          <Button size="sm" data-testid="quota-save"
                            disabled={!canWrite} loading={update.isPending}
                            onClick={() => void saveLimit()}>
                            {ct("保存")}
                          </Button>
                          <Button size="sm" variant="ghost" onClick={() => setEditing(null)}>
                            {ct("取消")}
                          </Button>
                        </>
                      ) : (
                        <Button size="sm" variant="ghost" disabled={!canWrite}
                          data-testid="quota-edit"
                          onClick={() =>
                            setEditing({ quotaId: row.quotaId, value: String(row.limit) })}>
                          {ct("改限额")}
                        </Button>
                      )}
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      <div className={styles.head}>
        <h2>{ct("用户 × 专家配额")}</h2>
        <span>{ct("只列有 user_agent 限制或近 30 天有用量的组合；0 = 禁止调用")}</span>
        <span className={styles.spacer} />
        <Button size="sm" variant="ghost" onClick={() => void exportMatrix()}>
          {ct("导出 CSV")}
        </Button>
        <Button size="sm" variant="ghost" disabled={!canWrite}
          onClick={() => fileRef.current?.click()}>
          {ct("导入 CSV")}
        </Button>
        <input ref={fileRef} type="file" accept=".csv,text/csv" hidden
          data-testid="quota-import" onChange={(event) => void importMatrix(event)} />
      </div>
      <form className={styles.filterForm}
        onSubmit={(event) => {
          event.preventDefault();
          setEdits({});
          setMatrixQuery(matrixInput.trim());
        }}>
        <label>{ct("搜索")}
          <input
            data-testid="quota-matrix-search"
            placeholder={ct("用户名 / 用户 ID / 专家名 / 专家 ID")}
            value={matrixInput}
            onChange={(event) => setMatrixInput(event.target.value)}
          />
        </label>
        <Button type="submit" size="sm" variant="ghost">{ct("筛选")}</Button>
        <span className={styles.spacer} />
        <Button type="button" size="sm" data-testid="quota-matrix-save"
          disabled={!canWrite || Object.keys(edits).length === 0}
          loading={batch.isPending} onClick={() => void saveMatrix()}>
          {ct("批量保存")}
        </Button>
      </form>

      {matrix.isLoading ? <Loading label={ct("载入配额矩阵…")} /> : matrix.isError ? (
        <ErrorState message={ct("配额矩阵加载失败")} onRetry={() => void matrix.refetch()} />
      ) : matrixRows.length === 0 ? (
        <Empty title={ct("暂无用户×专家记录")} hint={ct("有调用或配置额度后会出现在这里。")} />
      ) : (
        <div className={styles.tableWrap}>
          <table className={styles.table}>
            <thead>
              <tr>
                <th>{ct("用户")}</th><th>{ct("专家")}</th><th>{ct("请求数")}</th><th>Token</th>
                <th>{ct("费用")}</th><th>{ct("最近使用")}</th><th style={{ width: 200 }}>{ct("请求上限")}</th>
              </tr>
            </thead>
            <tbody>
              {matrixRows.map((row) => {
                const key = keyOf(row.userId, row.agentId);
                const value = edits[key] ?? (
                  row.limits.requests ? String(row.limits.requests.limit) : ""
                );
                return (
                  <tr key={key} data-testid="quota-matrix-row">
                    <td>
                      <div className={styles.mono}>{row.userId}</div>
                      <div className={styles.muted}>
                        {row.displayName || row.username || "—"}
                      </div>
                    </td>
                    <td>
                      <div className={styles.mono}>{row.agentId}</div>
                      <div className={styles.muted}>{row.agentName || ct("已删除")}</div>
                    </td>
                    <td className={styles.mono}>{usageLabel(row.limits.requests)}</td>
                    <td className={styles.mono}>{usageLabel(row.limits.tokens)}</td>
                    <td className={styles.mono}>{usageLabel(row.limits.cost)}</td>
                    <td className={styles.muted}>
                      {row.lastUsedAt
                        ? new Date(row.lastUsedAt * 1000).toLocaleDateString()
                        : "—"}
                    </td>
                    <td>
                      <div className={styles.rowActions}>
                        <input
                          className={styles.limitInput}
                          data-testid="quota-matrix-limit"
                          type="number"
                          min={0}
                          placeholder={ct("不限")}
                          disabled={!canWrite}
                          value={value}
                          onChange={(event) =>
                            setEdits({ ...edits, [key]: event.target.value })}
                        />
                        <Button size="sm" variant="ghost"
                          data-testid="quota-matrix-explain"
                          onClick={() => void explain(row.userId, row.agentId)}>
                          {ct("解释")}
                        </Button>
                      </div>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}
