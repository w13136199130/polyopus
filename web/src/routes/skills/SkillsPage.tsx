/** 技能包：tenant-wide catalog of expert skills (per-expert storage). */

import { useEffect, useMemo, useState } from "react";
import { useSearchParams } from "react-router";
import {
  Button,
  Chip,
  Dialog,
  Drawer,
  Empty,
  ErrorState,
  Loading,
  StatusTag,
} from "@/components/ui";
import { PageShell } from "@/layouts/PageShell";
import { useCan } from "@/lib/auth/permissions";
import { useAgents } from "@/features/agents/api";
import type { SkillCatalogItem } from "@/lib/api/wire";
import {
  useAgentSkill,
  useCreateSkill,
  useDeleteSkill,
  useSkillCatalog,
  useToggleSkill,
  useUpdateSkill,
} from "@/features/skills/api";
import styles from "./SkillsPage.module.css";

type Filter = "all" | "enabled" | "disabled";

const FILTERS: ReadonlyArray<readonly [Filter, string]> = [
  ["all", "全部"],
  ["enabled", "已启用"],
  ["disabled", "已停用"],
];

interface FormState {
  agentId: string;
  slug: string;
  name: string;
  description: string;
  content: string;
}

const EMPTY_FORM: FormState = {
  agentId: "", slug: "", name: "", description: "", content: "",
};

export function SkillsPage() {
  const [params] = useSearchParams();
  const agentParam = params.get("agent") ?? "";
  const canWrite = useCan("agent:write");
  const catalog = useSkillCatalog();
  const agentsQuery = useAgents();
  const [search, setSearch] = useState("");
  const [filter, setFilter] = useState<Filter>("all");
  const [open, setOpen] = useState(false);
  const [editing, setEditing] = useState<SkillCatalogItem | null>(null);
  const [form, setForm] = useState<FormState>(EMPTY_FORM);
  const [deleting, setDeleting] = useState<SkillCatalogItem | null>(null);

  const agents = useMemo(
    () => (agentsQuery.data?.items ?? []).filter((agent) => agent.status !== "disabled"),
    [agentsQuery.data],
  );
  const detail = useAgentSkill(editing?.agentId ?? null, editing?.slug ?? null);
  const create = useCreateSkill(form.agentId);
  const update = useUpdateSkill(editing?.agentId ?? "");
  const toggle = useToggleSkill(editing?.agentId ?? form.agentId);
  const remove = useDeleteSkill(deleting?.agentId ?? "");

  useEffect(() => {
    if (!detail.data || !open) return;
    setForm({
      agentId: editing?.agentId ?? "",
      slug: detail.data.slug,
      name: detail.data.name,
      description: detail.data.description,
      content: detail.data.content ?? "",
    });
  }, [detail.data, editing?.agentId, open]);

  const items = useMemo(() => {
    const needle = search.trim().toLowerCase();
    return (catalog.data?.items ?? []).filter((item) => {
      if (filter === "enabled" && !item.enabled) return false;
      if (filter === "disabled" && item.enabled) return false;
      if (agentParam && item.agentId !== agentParam) return false;
      if (!needle) return true;
      return `${item.name} ${item.slug} ${item.description} ${item.agentName}`
        .toLowerCase()
        .includes(needle);
    });
  }, [catalog.data, search, filter, agentParam]);

  function openCreate() {
    setEditing(null);
    setForm({
      ...EMPTY_FORM,
      agentId: agentParam || agents[0]?.agentId || "",
    });
    setOpen(true);
  }

  function openEdit(item: SkillCatalogItem) {
    setEditing(item);
    setForm({
      agentId: item.agentId,
      slug: item.slug,
      name: item.name,
      description: item.description,
      content: "",
    });
    setOpen(true);
  }

  function save() {
    if (!form.agentId || !form.slug.trim() || !form.name.trim()) return;
    if (editing) {
      update.mutate({
        slug: editing.slug,
        name: form.name.trim(),
        description: form.description,
        content: form.content,
      }, { onSuccess: () => setOpen(false) });
    } else {
      create.mutate({
        slug: form.slug.trim(),
        name: form.name.trim(),
        description: form.description,
        content: form.content,
      }, { onSuccess: () => setOpen(false) });
    }
  }

  return (
    <PageShell
      title="技能包"
      subtitle="技能随专家保存；启用后会在该专家的会话中注入系统提示。"
      actions={(
        <Button data-testid="skill-new" disabled={!canWrite} onClick={openCreate}>
          ＋ 新建技能
        </Button>
      )}
      filters={(
        <div className={styles.filters}>
          <div className={styles.chips}>
            {FILTERS.map(([key, label]) => (
              <Chip
                key={key}
                active={filter === key}
                onClick={() => setFilter(key)}
                data-testid={`skill-filter-${key}`}
              >
                {label}
              </Chip>
            ))}
          </div>
          <span className={styles.count}>
            共 {(catalog.data?.items ?? []).length} 个技能
          </span>
          <span className={styles.spacer} />
          <input
            className={styles.search}
            type="search"
            placeholder="搜索技能、专家或描述"
            aria-label="搜索技能"
            data-testid="skill-search"
            value={search}
            onChange={(event) => setSearch(event.target.value)}
          />
        </div>
      )}
    >
      <div className={styles.page}>
        {catalog.isLoading ? <Loading label="载入技能…" /> : catalog.isError ? (
          <ErrorState message="技能加载失败" onRetry={() => void catalog.refetch()} />
        ) : items.length === 0 ? (
          <Empty
            title={search ? "没有匹配的技能" : "还没有技能"}
            hint="在专家配置里创建技能，或用右上角「新建技能」。"
          />
        ) : (
          <div className={styles.grid}>
            {items.map((item) => (
              <article
                key={`${item.agentId}:${item.slug}`}
                className={styles.card}
                data-testid="skill-row"
              >
                <div className={styles.head}>
                  <span className={styles.glyph}>✦</span>
                  <b>{item.name}</b>
                  <StatusTag
                    tone={item.enabled ? "green" : "neutral"}
                    testId="skill-status"
                  >
                    {item.enabled ? "已启用" : "已停用"}
                  </StatusTag>
                </div>
                <div className={styles.meta}>
                  <span>{item.agentName}</span>
                  <code>{item.slug}</code>
                </div>
                <p className={styles.desc}>
                  {item.description || "暂无描述"}
                </p>
                <div className={styles.actions}>
                  <Button
                    size="sm"
                    variant="outline"
                    data-testid="skill-edit"
                    disabled={!canWrite}
                    onClick={() => openEdit(item)}
                  >
                    编辑
                  </Button>
                  <Button
                    size="sm"
                    variant="ghost"
                    data-testid="skill-toggle"
                    disabled={!canWrite}
                    loading={toggle.isPending}
                    onClick={() => toggle.mutate({
                      slug: item.slug, enabled: !item.enabled,
                    })}
                  >
                    {item.enabled ? "停用" : "启用"}
                  </Button>
                  <span className={styles.spacer} />
                  <Button
                    size="sm"
                    variant="ghost"
                    className={styles.danger}
                    data-testid="skill-delete"
                    disabled={!canWrite}
                    onClick={() => setDeleting(item)}
                  >
                    删除
                  </Button>
                </div>
              </article>
            ))}
          </div>
        )}
      </div>

      <Drawer
        open={open}
        onOpenChange={setOpen}
        title={editing ? "编辑技能" : "新建技能"}
        description="技能以 SKILL.md + manifest 保存；发布专家后随版本生效。"
        width={520}
      >
        <div className={styles.form}>
          <label className={styles.field}>
            所属专家
            <select
              data-testid="skill-agent"
              value={form.agentId}
              disabled={editing !== null}
              onChange={(event) => setForm({ ...form, agentId: event.target.value })}
            >
              <option value="">选择专家</option>
              {agents.map((agent) => (
                <option key={agent.agentId} value={agent.agentId}>
                  {agent.name}
                </option>
              ))}
            </select>
          </label>
          <label className={styles.field}>
            Slug
            <input
              data-testid="skill-slug"
              value={form.slug}
              disabled={editing !== null}
              placeholder="log-triage"
              onChange={(event) => setForm({ ...form, slug: event.target.value })}
            />
          </label>
          <label className={styles.field}>
            名称
            <input
              data-testid="skill-name"
              value={form.name}
              placeholder="日志排查"
              onChange={(event) => setForm({ ...form, name: event.target.value })}
            />
          </label>
          <label className={styles.field}>
            描述
            <input
              data-testid="skill-description"
              value={form.description}
              onChange={(event) =>
                setForm({ ...form, description: event.target.value })}
            />
          </label>
          <label className={styles.field}>
            技能内容（Markdown）
            <textarea
              data-testid="skill-content"
              rows={12}
              className={styles.mono}
              value={form.content}
              placeholder={"## 何时使用\n\n- …"}
              onChange={(event) => setForm({ ...form, content: event.target.value })}
            />
          </label>
          {detail.isLoading && editing ? <Loading label="读取技能…" /> : null}
          <div className={styles.actions}>
            <Button variant="secondary" onClick={() => setOpen(false)}>取消</Button>
            <Button
              data-testid="skill-save"
              loading={create.isPending || update.isPending}
              disabled={!form.agentId || !form.slug.trim() || !form.name.trim()}
              onClick={save}
            >
              保存
            </Button>
          </div>
        </div>
      </Drawer>

      <Dialog
        open={deleting !== null}
        onOpenChange={(next) => { if (!next) setDeleting(null); }}
        title="删除技能？"
        width={400}
        align="top"
        footer={(
          <>
            <Button variant="secondary" onClick={() => setDeleting(null)}>取消</Button>
            <Button
              variant="danger"
              data-testid="skill-delete-confirm"
              loading={remove.isPending}
              onClick={() => remove.mutate(deleting?.slug ?? "", {
                onSuccess: () => setDeleting(null),
              })}
            >
              删除
            </Button>
          </>
        )}
      >
        <p className={styles.dialogText}>
          将删除「{deleting?.name}」；发布版本中的快照不受影响，回滚可以恢复。
        </p>
      </Dialog>
    </PageShell>
  );
}
