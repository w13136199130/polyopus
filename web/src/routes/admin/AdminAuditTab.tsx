/** Admin → 安全防护 / 审计日志: filtered read-only audit trail. */
import { apiErrorMessage } from "@/lib/api/client";

import { useEffect, useMemo, useState } from "react";
import { Button, ErrorState, Loading } from "@/components/ui";
import { useAudit } from "@/features/admin/api";
import { adminOpsText, useAdminOpsT } from "@/lib/adminOpsI18n";
import { useLocale } from "@/lib/i18n";
import styles from "./AdminSecurity.module.css";

const ACTION_LABELS: Record<string, string> = {
  login: "登录",
  logout: "退出登录",
  "user.create": "创建用户",
  "user.update": "更新用户",
  "user.delete": "删除用户",
  "user.reset_password": "重置密码",
  "invite.create": "创建邀请",
  "invite.revoke": "撤回邀请",
  "role.create": "创建角色",
  "role.update": "更新角色",
  "role.delete": "删除角色",
  "group.create": "创建分组",
  "group.update": "更新分组",
  "group.delete": "删除分组",
  "security.policy.publish": "发布安全策略",
  "security.policy.rollback": "回滚安全策略",
  "security.settings.update": "保存安全设置",
  "security.command_guard.warn": "命令防护警告",
  "agent.create": "创建专家",
  "agent.update": "更新专家",
  "agent.delete": "删除专家",
  "cron.run": "定时任务执行成功",
  "tool.call": "工具调用",
  "plugin.call": "插件调用",
  "channel.approval_denied": "通道审批拒绝",
  "ticket.stop": "停止任务",
};

function actionLabel(action: string): string {
  return adminOpsText(ACTION_LABELS[action] ?? action);
}

function messageOf(error: unknown): string {
  return apiErrorMessage(error);
}

function formatTime(seconds: number): string {
  const date = new Date(seconds * 1000);
  const pad = (value: number) => String(value).padStart(2, "0");
  return `${date.getFullYear()}/${pad(date.getMonth() + 1)}/${pad(date.getDate())} `
    + `${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(date.getSeconds())}`;
}

interface AppliedFilter {
  actorId: string;
  action: string;
  since?: number;
  limit: number;
}

export function AdminAuditTab({
  onNotice, onError,
}: {
  onNotice: (message: string) => void;
  onError: (message: string) => void;
}) {
  const ct = useAdminOpsT();
  const locale = useLocale();
  const [actorId, setActorId] = useState("");
  const [action, setAction] = useState("");
  const [startDate, setStartDate] = useState("");
  const [limit, setLimit] = useState(100);
  const [applied, setApplied] = useState<AppliedFilter>({
    actorId: "", action: "", limit: 100,
  });
  const [actorCatalog, setActorCatalog] = useState<Record<string, string>>({});
  const [actionCatalog, setActionCatalog] = useState<string[]>([]);
  const [expandedId, setExpandedId] = useState<string | null>(null);

  const query = useAudit({
    action: applied.action || undefined,
    actorId: applied.actorId || undefined,
    since: applied.since,
    limit: applied.limit,
  });
  const rows = useMemo(() => query.data?.items ?? [], [query.data]);

  useEffect(() => {
    if (!rows.length) return;
    setActorCatalog((current) => {
      const next = { ...current };
      for (const row of rows) {
        if (!row.actorId) continue;
        next[row.actorId] = row.actorName || next[row.actorId] || row.actorId;
      }
      return next;
    });
    setActionCatalog((current) => {
      const merged = new Set(current);
      for (const row of rows) merged.add(row.action);
      return [...merged].sort();
    });
  }, [rows]);

  const actorOptions = useMemo(
    () => Object.entries(actorCatalog).sort(([, left], [, right]) =>
      left.localeCompare(right)),
    [actorCatalog],
  );
  const actionOptions = useMemo(() => {
    const merged = new Set([
      ...Object.keys(ACTION_LABELS), ...actionCatalog,
    ]);
    if (action) merged.add(action);
    return [...merged].sort((left, right) =>
      actionLabel(left).localeCompare(actionLabel(right), locale));
  }, [actionCatalog, action, locale]);

  function applyFilter() {
    let since: number | undefined;
    if (startDate) {
      const parsed = new Date(`${startDate}T00:00:00`).getTime();
      if (Number.isFinite(parsed)) since = Math.floor(parsed / 1000);
    }
    setApplied({ actorId, action, since, limit });
  }

  async function exportAs(format: "csv" | "jsonl" | "json") {
    const params = new URLSearchParams();
    if (applied.action) params.set("action", applied.action);
    if (applied.actorId) params.set("actorId", applied.actorId);
    if (applied.since !== undefined) params.set("since", String(applied.since));
    params.set("format", format);
    try {
      const response = await fetch(`/api/v1/admin/audit/export?${params}`, {
        credentials: "include",
      });
      if (!response.ok) throw new Error(ct("导出失败：HTTP {status}", {
        status: response.status,
      }));
      const text = await response.text();
      const url = URL.createObjectURL(new Blob([text], { type: "text/plain" }));
      const anchor = document.createElement("a");
      anchor.href = url;
      anchor.download = `audit.${format}`;
      anchor.click();
      URL.revokeObjectURL(url);
      onNotice(ct("已导出 audit.{format}", { format }));
    } catch (err) {
      onError(messageOf(err));
    }
  }

  return (
    <div className={styles.auditContent} data-testid="security-audit-panel">
      <div className={styles.tabIntro}>
        <span className={styles.tabIntroIcon}>
          <svg width="17" height="17" viewBox="0 0 24 24" fill="none"
            stroke="currentColor" strokeWidth="1.8" strokeLinecap="round"
            strokeLinejoin="round" aria-hidden="true">
            <path d="M3 4h18v16H3zM3 9h18M3 15h18M9 4v16M15 4v16" />
          </svg>
        </span>
        <div>
          <h2>{ct("审计日志")}</h2>
          <p>{ct("查看系统操作与安全相关事件。")}</p>
        </div>
      </div>

      <div className={styles.auditFilters}>
        <label className={styles.filterField}>
          <span>{ct("操作者:")}</span>
          <select
            data-testid="audit-actor"
            value={actorId}
            onChange={(event) => setActorId(event.target.value)}
          >
            <option value="">{ct("选择操作者")}</option>
            <option value="system">{ct("系统")}</option>
            {actorOptions.map(([id, label]) => (
              <option key={id} value={id}>{label}</option>
            ))}
            {actorId && actorId !== "system" && !actorCatalog[actorId] ? (
              <option value={actorId}>{actorId}</option>
            ) : null}
          </select>
        </label>
        <label className={styles.filterField}>
          <span>{ct("操作:")}</span>
          <select
            data-testid="audit-action"
            value={action}
            onChange={(event) => setAction(event.target.value)}
          >
            <option value="">{ct("选择操作类型")}</option>
            {actionOptions.map((key) => (
              <option key={key} value={key}>{actionLabel(key)}</option>
            ))}
          </select>
        </label>
        <label className={styles.filterField}>
          <span>{ct("起始时间:")}</span>
          <input
            type="date"
            data-testid="audit-since"
            value={startDate}
            onChange={(event) => setStartDate(event.target.value)}
          />
        </label>
        <label className={styles.filterField}>
          <span>{ct("条数:")}</span>
          <select
            data-testid="audit-limit"
            value={limit}
            onChange={(event) => setLimit(Number(event.target.value))}
          >
            <option value={50}>50</option>
            <option value={100}>100</option>
            <option value={200}>200</option>
          </select>
        </label>
        <Button
          size="sm"
          data-testid="audit-filter"
          onClick={applyFilter}
        >
          {ct("筛选")}
        </Button>
        <Button
          size="sm"
          variant="outline"
          data-testid="audit-refresh"
          onClick={() => void query.refetch()}
        >
          {ct("刷新")}
        </Button>
        <span className={styles.muted} />
        <Button
          size="sm"
          variant="ghost"
          onClick={() => void exportAs("csv")}
        >
          {ct("导出 CSV")}
        </Button>
        <Button
          size="sm"
          variant="ghost"
          onClick={() => void exportAs("jsonl")}
        >
          {ct("导出 JSONL")}
        </Button>
      </div>

      {query.isLoading ? (
        <Loading label={ct("载入审计日志…")} />
      ) : query.isError ? (
        <ErrorState
          message={ct("审计加载失败")}
          onRetry={() => void query.refetch()}
        />
      ) : rows.length === 0 ? (
        <div className={styles.emptyAudit}>{ct("没有匹配的审计记录")}</div>
      ) : (
        <div className={styles.auditTableWrap}>
          <table className={styles.auditTable}>
            <thead>
              <tr>
                <th style={{ width: 165 }}>{ct("时间")}</th>
                <th style={{ width: 120 }}>{ct("操作者")}</th>
                <th style={{ width: 190 }}>{ct("操作")}</th>
                <th style={{ width: 220 }}>{ct("目标")}</th>
                <th>{ct("详情")}</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((row) => {
                const target = row.resourceType
                  ? `${row.resourceType}/${row.resourceId ?? ""}`
                  : row.ticketId
                    ? `ticket/${row.ticketId}`
                    : "—";
                const detail = JSON.stringify(row.detail);
                const expanded = expandedId === row.auditId;
                return (
                  <tr key={row.auditId} data-testid="audit-row">
                    <td className={styles.auditTime}>{formatTime(row.createdAt)}</td>
                    <td className={styles.auditActor}>
                      {row.actorName || row.actorId || ct("系统")}
                    </td>
                    <td>
                      <span className={styles.auditAction} title={row.action}>
                        {actionLabel(row.action)}
                      </span>
                    </td>
                    <td className={styles.auditTarget}>{target}</td>
                    <td>
                      <div className={styles.auditDetail}>
                        {detail.length > 80 && !expanded ? (
                          <>
                            <span>{detail.slice(0, 80)}…</span>
                            <button
                              type="button"
                              onClick={() => setExpandedId(row.auditId)}
                            >
                              {ct("展开")}
                            </button>
                          </>
                        ) : (
                          <>
                            <pre>{detail === "{}" ? "—" : detail}</pre>
                            {detail.length > 80 ? (
                              <button
                                type="button"
                                onClick={() => setExpandedId(null)}
                              >
                                {ct("收起")}
                              </button>
                            ) : null}
                          </>
                        )}
                      </div>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}
