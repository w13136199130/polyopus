import { Button, Table, type Column } from "@/components/ui";
import type { AgentRow } from "@/lib/api/wire";
import { useExpertT } from "@/lib/expertI18n";
import styles from "./AgentsPage.module.css";

export interface AgentsTableProps {
  agents: readonly AgentRow[];
  canWrite: boolean;
  canManage: (agent: AgentRow) => boolean;
  onOpen: (agent: AgentRow) => void;
  onTest: (agent: AgentRow) => void;
  onPublish: (agent: AgentRow) => void;
  onDelete: (agent: AgentRow) => void;
}

function updatedAt(ts: number): string {
  return new Date(ts * 1000).toLocaleDateString();
}

/** Table view for 我的专家, mirroring the card's columns (docs/52 §4). */
export function AgentsTable({
  agents,
  canWrite,
  canManage,
  onOpen,
  onTest,
  onPublish,
  onDelete,
}: AgentsTableProps) {
  const ct = useExpertT();
  const columns: Array<Column<AgentRow>> = [
    {
      key: "name",
      header: ct("专家"),
      render: (agent) => (
        <div className={styles.cellName}>
          <b>{agent.name}</b>
          <small>{agent.agentId}</small>
          {canWrite && !canManage(agent) ? (
            <small>{ct("共享 · 只读")}</small>
          ) : null}
        </div>
      ),
    },
    {
      key: "status",
      header: ct("状态"),
      width: "110px",
      render: (agent) => (
        <span
          className={`${styles.status} ${
            agent.status === "published" ? styles.statusOn : styles.statusDraft
          }`}
          data-testid="agent-status"
        >
          {agent.status === "published"
            ? ct("已发布 v{version}", { version: agent.version })
            : ct("草稿")}
        </span>
      ),
    },
    {
      key: "model",
      header: ct("模型"),
      width: "160px",
      render: (agent) => agent.model || ct("默认模型"),
    },
    {
      key: "updated",
      header: ct("更新时间"),
      width: "110px",
      render: (agent) => updatedAt(agent.updatedAt),
    },
    {
      key: "actions",
      header: ct("操作"),
      width: "220px",
      render: (agent) => {
        const manageable = canWrite && canManage(agent);
        return (
          <div className={styles.rowActions}>
            <Button
              size="sm"
              variant="ghost"
              disabled={!manageable}
              onClick={() => onOpen(agent)}
            >
              {ct("打开")}
            </Button>
            <Button size="sm" variant="ghost" disabled={!manageable} onClick={() => onTest(agent)}>
              {ct("试运行")}
            </Button>
            <Button size="sm" variant="ghost" disabled={!manageable} onClick={() => onPublish(agent)}>
              {ct("发布")}
            </Button>
            <Button size="sm" variant="ghost" disabled={!manageable} onClick={() => onDelete(agent)}>
              {ct("删除")}
            </Button>
          </div>
        );
      },
    },
  ];

  return (
    <div className={styles.tableWrap}>
      <Table
        caption={ct("专家列表")}
        columns={columns}
        rows={agents}
        rowKey={(agent) => agent.agentId}
      />
    </div>
  );
}
