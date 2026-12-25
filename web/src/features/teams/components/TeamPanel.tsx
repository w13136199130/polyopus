import { useEffect, useState } from "react";
import { useNavigate } from "react-router";
import { Button, Dialog, Drawer, Empty, ErrorState, Loading, useToastFeedback } from "@/components/ui";
import { useCan } from "@/lib/auth/permissions";
import type { AgentRow, TeamMode, TeamRow } from "@/lib/api/wire";
import { useCreateTeam, useRunTeam, useStopTeam, useTeams } from "@/features/teams/api";
import { useExpertT } from "@/lib/expertI18n";
import styles from "./TeamPanel.module.css";

function dateOf(ts: number): string {
  const date = new Date(ts * 1000);
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`;
}

const MODE_LABEL: Record<string, string> = {
  parallel_fanout: "并行派发",
  supervisor: "监督者",
};

const PLANNER_LABEL: Record<string, string> = {
  none: "无规划",
  caller: "调用方计划",
  lead: "负责人模型",
  fallback: "降级兜底",
};

const RUN_STATE_LABEL: Record<string, string> = {
  planning: "规划中",
  planned: "已规划",
  running: "运行中",
  completed: "已完成",
  degraded: "部分完成",
  failed: "失败",
  cancelled: "已取消",
};

const TASK_STATE_LABEL: Record<string, string> = {
  pending: "待运行",
  running: "运行中",
  ended: "完成",
  dead: "失败",
};

function TeamCard({
  team,
  canWrite,
  onRun,
  onStop,
}: {
  team: TeamRow;
  canWrite: boolean;
  onRun: () => void;
  onStop: () => void;
}) {
  const ct = useExpertT();
  return (
    <article className={styles.card} data-testid="team-row">
      <header className={styles.head}>
        <div className={styles.titleBlock}>
          <h2 className={styles.name}>{team.name}</h2>
          <span className={styles.count}>{ct("{n} 名成员", { n: team.memberCount })}</span>
        </div>
        <span className={styles.updated}>{dateOf(team.updatedAt)}</span>
      </header>
      <p className={styles.desc}>{team.description || ct("无描述")}</p>
      {team.members.length === 0 ? (
        <span className={styles.noMembers}>{ct("暂无成员")}</span>
      ) : (
        <div className={styles.members}>
          {team.members.map((member) => (
            <span key={member.agentId} className={styles.member}>
              {member.role === "lead" ? <i className={styles.lead}>{ct("负责人")}</i> : null}
              {member.name}
              <em className={styles.memberState}>
                {member.status === "published" ? `v${member.version}` : ct("草稿")}
              </em>
            </span>
          ))}
        </div>
      )}
      <LatestRunSummary team={team} />
      <div className={styles.actions}>
        <Button
          size="sm"
          data-testid="team-run"
          disabled={!canWrite || team.memberCount === 0}
          title={team.memberCount === 0 ? ct("先给团队添加成员") : undefined}
          onClick={onRun}
        >
          {ct("运行")}
        </Button>
        <Button size="sm" variant="ghost" disabled={!canWrite} onClick={onStop}>
          {ct("停止")}
        </Button>
      </div>
    </article>
  );
}

function LatestRunSummary({ team }: { team: TeamRow }) {
  const ct = useExpertT();
  const run = team.latestRun;
  if (!run) return null;
  const tasks = run.plan?.tasks ?? [];
  const delegations = new Map(
    (team.latestDelegations ?? []).map((item) => [item.taskId, item]),
  );
  return (
    <section className={styles.latestRun} data-testid="team-latest-run">
      <div className={styles.runMeta} data-testid="team-latest-run-meta">
        <span>{ct("状态：{value}", { value: ct(RUN_STATE_LABEL[run.state] ?? run.state) })}</span>
        <span>{ct("模式：{value}", { value: ct(MODE_LABEL[run.mode] ?? run.mode) })}</span>
        <span>{ct("规划：{value}", { value: ct(PLANNER_LABEL[run.planner] ?? run.planner) })}</span>
        {run.fallbackReason ? (
          <span data-testid="team-fallback-reason">{ct("降级：{reason}", { reason: run.fallbackReason })}</span>
        ) : null}
      </div>
      {tasks.length === 0 ? (
        <p className={styles.runTask}>{run.task}</p>
      ) : (
        <ol className={styles.taskList}>
          {tasks.map((task) => {
            const delegation = delegations.get(task.id);
            const result = delegation?.result ?? null;
            const summary = typeof result?.summary === "string"
              ? result.summary
              : (delegation?.summary ?? "");
            const artifacts = Array.isArray(result?.artifacts)
              ? (result.artifacts as Array<Record<string, unknown>>)
              : [];
            return (
              <li
                key={task.id}
                className={styles.taskItem}
                data-testid="team-task"
                data-task-id={task.id}
              >
                <div className={styles.taskHead}>
                  <strong>{task.id}</strong>
                  <span>{delegation?.speaker ?? task.memberAgentId}</span>
                  <span data-testid="team-task-state">
                    {ct(TASK_STATE_LABEL[delegation?.state ?? "pending"]
                      ?? delegation?.state ?? "待运行")}
                  </span>
                  <span>{ct("优先级 {n}", { n: task.priority ?? 0 })}</span>
                  {task.dependsOn?.length ? (
                    <span data-testid="team-task-deps">
                      {ct("依赖 {list}", { list: task.dependsOn.join("、") })}
                    </span>
                  ) : null}
                </div>
                <p className={styles.runTask}>{task.task}</p>
                {summary ? (
                  <p className={styles.taskSummary} data-testid="team-task-summary">
                    {summary.slice(0, 300)}
                  </p>
                ) : null}
                {artifacts.length ? (
                  <div className={styles.taskArtifacts} data-testid="team-task-artifacts">
                    {ct("产物：")}{artifacts.map((item) => (
                      <code key={String(item.artifactId ?? item.ref)}>
                        {String(item.artifactId ?? item.ref ?? "")}
                      </code>
                    ))}
                  </div>
                ) : null}
              </li>
            );
          })}
        </ol>
      )}
    </section>
  );
}

/** Team roster + create/run/stop (v1.1 orchestration slice 2). */
export function TeamPanel({ agents }: { agents: readonly AgentRow[] }) {
  const ct = useExpertT();
  const query = useTeams();
  const navigate = useNavigate();
  const canWrite = useCan("team:write");
  const createTeam = useCreateTeam();
  const runTeam = useRunTeam();
  const stopTeam = useStopTeam();

  const [createOpen, setCreateOpen] = useState(false);
  const [runTarget, setRunTarget] = useState<TeamRow | null>(null);
  const [stopTarget, setStopTarget] = useState<TeamRow | null>(null);
  const { setNotice, setError } = useToastFeedback();

  const published = agents.filter((agent) => agent.status === "published");
  const items = query.data?.items ?? [];

  return (
    <div data-testid="teams-page" className={styles.wrap}>
      <div className={styles.toolbar}>
        <span className={styles.toolbarCount}>{ct("共 {n} 个团队", { n: items.length })}</span>
        <Button size="sm" variant="ghost" onClick={() => void query.refetch()} loading={query.isFetching}>
          {ct("刷新")}
        </Button>
        <Button
          size="sm"
          data-testid="team-new"
          disabled={!canWrite}
          onClick={() => {
            setError(null);
            setCreateOpen(true);
          }}
        >
          ＋ {ct("新建团队")}
        </Button>
      </div>

      <p className={styles.executionNote} data-testid="team-execution-note">
        {ct("支持并行派发与监督者模式：默认同一任务发送给成员；监督者模式由负责人模型规划任务 DAG（依赖/优先级/预算），规划失败自动降级为并行兜底；成员之间不进行协商。")}
      </p>

      {query.isLoading ? (
        <Loading label={ct("载入团队…")} />
      ) : query.isError ? (
        <ErrorState message={ct("团队加载失败")} onRetry={() => void query.refetch()} />
      ) : items.length === 0 ? (
        <Empty
          title={ct("还没有团队")}
          hint={ct("创建一个团队并选入已发布专家，运行时会并行派发同一任务并汇总结果。")}
          action={canWrite ? { label: ct("新建团队"), onClick: () => setCreateOpen(true) } : undefined}
        />
      ) : (
        <div className={styles.grid}>
          {items.map((team) => (
            <TeamCard
              key={team.teamId}
              team={team}
              canWrite={canWrite}
              onRun={() => {
                setError(null);
                setRunTarget(team);
              }}
              onStop={() => setStopTarget(team)}
            />
          ))}
        </div>
      )}

      <CreateTeamDrawer
        open={createOpen}
        onOpenChange={setCreateOpen}
        agents={published}
        canWrite={canWrite}
        pending={createTeam.isPending}
        onCreate={async (body) => {
          const team = await createTeam.mutateAsync(body);
          setNotice(ct("已创建团队 {name}", { name: team.name }));
        }}
        onError={setError}
      />

      <RunTeamDrawer
        team={runTarget}
        onClose={() => setRunTarget(null)}
        canWrite={canWrite}
        pending={runTeam.isPending}
        onRun={async (task, memberIds, mode, budget) => {
          if (!runTarget) return;
          const result = await runTeam.mutateAsync({
            teamId: runTarget.teamId, task, memberIds, mode, budget,
          });
          setRunTarget(null);
          const label = result.mode === "supervisor"
            ? ct("监督者{mode}", { mode: result.planner === "fallback" ? ct("（已降级）") : "" })
            : ct("并行派发");
          setNotice(ct("已以{mode}派发 {n} 名成员", {
            mode: label, n: result.delegations.length,
          }));
          navigate(`/chat/${encodeURIComponent(result.roomThreadId)}`);
        }}
        onError={setError}
      />

      <Dialog
        open={stopTarget !== null}
        onOpenChange={(open) => { if (!open) setStopTarget(null); }}
        title={ct("停止团队运行")}
        description={stopTarget
          ? ct("将停止「{name}」当前房间内的运行。", { name: stopTarget.name })
          : undefined}
        footer={
          <>
            <Button variant="ghost" onClick={() => setStopTarget(null)}>{ct("取消")}</Button>
            <Button
              variant="danger"
              data-testid="team-stop-confirm"
              loading={stopTeam.isPending}
              onClick={() => {
                if (!stopTarget) return;
                stopTeam.mutate(stopTarget.teamId, {
                  onSuccess: () => setNotice(ct("已停止 {name}", { name: stopTarget.name })),
                  onError: (err) => setError(err instanceof Error ? err.message : ct("停止失败")),
                  onSettled: () => setStopTarget(null),
                });
              }}
            >
              {ct("确认停止")}
            </Button>
          </>
        }
      >
        <p className={styles.stopNote}>{ct("正在执行的成员并行派发会收到停止请求；已产生的任务保留。")}</p>
      </Dialog>
    </div>
  );
}

function CreateTeamDrawer({
  open,
  onOpenChange,
  agents,
  canWrite,
  pending,
  onCreate,
  onError,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  agents: readonly AgentRow[];
  canWrite: boolean;
  pending: boolean;
  onCreate: (body: {
    name: string; description?: string; leadId?: string; memberIds?: string[];
  }) => Promise<void>;
  onError: (message: string) => void;
}) {
  const ct = useExpertT();
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [leadId, setLeadId] = useState("");
  const [memberIds, setMemberIds] = useState<Set<string>>(new Set());

  function reset() {
    setName("");
    setDescription("");
    setLeadId("");
    setMemberIds(new Set());
  }

  return (
    <Drawer
      open={open}
      onOpenChange={(next) => { if (!next) reset(); onOpenChange(next); }}
      title={ct("新建团队")}
      description={ct("成员需为已发布专家；运行时并行派发同一任务并确定性汇总，当前没有自动规划型协调者。")}
      footer={
        <>
          <Button variant="ghost" onClick={() => onOpenChange(false)}>{ct("取消")}</Button>
          <Button
            type="submit"
            form="team-create-form"
            data-testid="team-create"
            loading={pending}
            disabled={!canWrite || !name.trim()}
          >
            {ct("创建团队")}
          </Button>
        </>
      }
    >
      <form
        id="team-create-form"
        className={styles.form}
        onSubmit={(event) => {
          event.preventDefault();
          void onCreate({
            name: name.trim(),
            description: description.trim() || undefined,
            leadId: leadId || undefined,
            memberIds: [...memberIds],
          }).then(() => {
            reset();
            onOpenChange(false);
          }).catch((err: unknown) => {
            onError(err instanceof Error ? err.message : ct("创建团队失败"));
          });
        }}
      >
        <label className={styles.field}>
          <span>{ct("团队名称 *")}</span>
          <input data-testid="team-name" required maxLength={100} value={name}
            onChange={(event) => setName(event.target.value)} placeholder={ct("例如：发布保障组")} />
        </label>
        <label className={styles.field}>
          <span>{ct("描述")}</span>
          <textarea rows={2} value={description}
            onChange={(event) => setDescription(event.target.value)} />
        </label>
        <label className={styles.field}>
          <span>{ct("负责人（仅展示，不参与自动派发）")}</span>
          <select data-testid="team-lead" value={leadId} onChange={(event) => setLeadId(event.target.value)}>
            <option value="">{ct("（暂不指定）")}</option>
            {agents.map((agent) => (
              <option key={agent.agentId} value={agent.agentId}>{agent.name}</option>
            ))}
          </select>
        </label>
        <div className={styles.field}>
          <span>{ct("成员")}</span>
          <div className={styles.memberPick}>
            {agents.length === 0 ? <em>{ct("还没有已发布专家")}</em> : null}
            {agents.map((agent) => (
              <label key={agent.agentId} className={styles.check} data-testid="team-member-option">
                <input
                  type="checkbox"
                  checked={memberIds.has(agent.agentId)}
                  onChange={(event) =>
                    setMemberIds((current) => {
                      const next = new Set(current);
                      if (event.target.checked) next.add(agent.agentId);
                      else next.delete(agent.agentId);
                      return next;
                    })}
                />
                {agent.name}
              </label>
            ))}
          </div>
        </div>
      </form>
    </Drawer>
  );
}

function RunTeamDrawer({
  team,
  onClose,
  canWrite,
  pending,
  onRun,
  onError,
}: {
  team: TeamRow | null;
  onClose: () => void;
  canWrite: boolean;
  pending: boolean;
  onRun: (
    task: string, memberIds: string[], mode: TeamMode,
    budget?: Record<string, unknown>,
  ) => Promise<void>;
  onError: (message: string) => void;
}) {
  const ct = useExpertT();
  const [task, setTask] = useState("");
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [mode, setMode] = useState<TeamMode>("parallel_fanout");
  const [maxTasks, setMaxTasks] = useState("8");
  const [maxTotalSeconds, setMaxTotalSeconds] = useState("3600");

  useEffect(() => {
    setTask("");
    setSelected(new Set());
    setMode(team?.mode ?? "parallel_fanout");
    setMaxTasks("8");
    setMaxTotalSeconds("3600");
  }, [team?.teamId, team?.mode]);

  const workers = (team?.members ?? []).filter((member) => member.role === "member");

  return (
    <Drawer
      open={team !== null}
      onOpenChange={(open) => { if (!open) onClose(); }}
      title={ct("运行团队")}
      description={team?.name}
      footer={
        <>
          <Button variant="ghost" onClick={onClose}>{ct("取消")}</Button>
          <Button
            type="submit"
            form="team-run-form"
            data-testid="team-run-submit"
            loading={pending}
            disabled={!canWrite || !task.trim() || (selected.size === 0 && workers.length === 0)}
          >
            {ct("开始运行")}
          </Button>
        </>
      }
    >
      <form
        id="team-run-form"
        className={styles.form}
        onSubmit={(event) => {
          event.preventDefault();
          void onRun(
            task.trim(),
            selected.size ? [...selected] : workers.map((member) => member.agentId),
            mode,
            {
              maxTasks: Math.max(1, Number(maxTasks) || 8),
              maxTotalSeconds: Math.max(1, Number(maxTotalSeconds) || 3600),
            },
          ).catch((err: unknown) => {
            onError(err instanceof Error ? err.message : ct("团队派发失败"));
          });
        }}
      >
        <p className={styles.runNote} data-testid="team-run-note">
          {mode === "supervisor"
            ? ct("监督者模式：负责人模型先规划任务 DAG（依赖、优先级与预算），规划失败自动降级为并行兜底；成员之间不协商。")
            : ct("并行派发：同一任务会原样发送给所选成员，结束后汇总各自结果；没有协调者自动拆解或协商。")}
        </p>
        <label className={styles.field}>
          <span>{ct("执行模式")}</span>
          <select
            data-testid="team-run-mode"
            value={mode}
            onChange={(event) => setMode(event.target.value as TeamMode)}
          >
            <option value="parallel_fanout">{ct("并行派发")}</option>
            <option value="supervisor">{ct("监督者模式")}</option>
          </select>
        </label>
        <div className={styles.budgetRow}>
          <label className={styles.field}>
            <span>{ct("最大任务数（预算）")}</span>
            <input
              data-testid="team-budget-max-tasks"
              type="number"
              min={1}
              max={32}
              value={maxTasks}
              onChange={(event) => setMaxTasks(event.target.value)}
            />
          </label>
          <label className={styles.field}>
            <span>{ct("最长运行秒数（预算）")}</span>
            <input
              data-testid="team-budget-max-seconds"
              type="number"
              min={1}
              max={86400}
              value={maxTotalSeconds}
              onChange={(event) => setMaxTotalSeconds(event.target.value)}
            />
          </label>
        </div>
        <label className={styles.field}>
          <span>{ct("任务内容 *")}</span>
          <textarea
            data-testid="team-run-task"
            rows={4}
            required
            value={task}
            onChange={(event) => setTask(event.target.value)}
            placeholder={ct("例如：检查本周发布说明，分别核对变更、风险和回滚步骤。")}
          />
        </label>
        <div className={styles.field}>
          <span>{ct("参与成员（不选则全部成员）")}</span>
          <div className={styles.memberPick}>
            {workers.length === 0 ? <em>{ct("团队还没有普通成员，请先补充成员。")}</em> : null}
            {workers.map((member) => (
              <label key={member.agentId} className={styles.check}>
                <input
                  type="checkbox"
                  checked={selected.has(member.agentId)}
                  onChange={(event) =>
                    setSelected((current) => {
                      const next = new Set(current);
                      if (event.target.checked) next.add(member.agentId);
                      else next.delete(member.agentId);
                      return next;
                    })}
                />
                {member.name}
              </label>
            ))}
          </div>
        </div>
      </form>
    </Drawer>
  );
}
