import { useEffect, useState } from "react";
import { Button, Drawer, useToast } from "@/components/ui";
import {
  useCreateAgent,
  useCreateAgentFromTemplate,
} from "@/features/agents/api";
import type { AgentRow, AgentTemplate } from "@/lib/api/wire";
import { useExpertT } from "@/lib/expertI18n";
import styles from "./AgentsPage.module.css";

export interface AgentCreateDrawerProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  templates: readonly AgentTemplate[];
  canWrite: boolean;
  initialTemplateId?: string | null;
  onCreated: (agent: AgentRow) => void;
}

/** 新建专家 drawer: template + name; created agents start as drafts. */
export function AgentCreateDrawer({
  open,
  onOpenChange,
  templates,
  canWrite,
  initialTemplateId,
  onCreated,
}: AgentCreateDrawerProps) {
  const ct = useExpertT();
  const createAgent = useCreateAgent();
  const createFromTemplate = useCreateAgentFromTemplate();
  const toast = useToast();
  const [template, setTemplate] = useState("");
  const [name, setName] = useState("");

  useEffect(() => {
    if (!open) return;
    const initial = templates.find((item) => item.id === initialTemplateId);
    setTemplate(initial?.id ?? "");
    setName(initial?.name ?? "");
  }, [open, initialTemplateId, templates]);

  function applyTemplate(id: string) {
    setTemplate(id);
    const found = templates.find((item) => item.id === id);
    if (found) setName(found.name);
  }

  async function submit(event: React.FormEvent) {
    event.preventDefault();
    try {
      const created = template
        ? await createFromTemplate.mutateAsync({
          templateId: template,
          name: name.trim(),
        })
        : await createAgent.mutateAsync({ name: name.trim() });
      onCreated(created);
      onOpenChange(false);
    } catch (err) {
      toast.error(err instanceof Error ? err.message : ct("创建失败"));
    }
  }

  return (
    <Drawer
      open={open}
      onOpenChange={onOpenChange}
      title={ct("新建专家")}
      description={ct("创建后为草稿，发布前不会进入对话选择器。")}
      footer={
        <>
          <Button variant="ghost" onClick={() => onOpenChange(false)}>{ct("取消")}</Button>
          <Button
            type="submit"
            form="agent-create-form"
            data-testid="agent-create"
            loading={createAgent.isPending || createFromTemplate.isPending}
            disabled={!canWrite || !name.trim()}
          >
            {ct("创建专家")}
          </Button>
        </>
      }
    >
      <form id="agent-create-form" className={styles.form} onSubmit={(event) => void submit(event)}>
        <label className={styles.field}>
          <span>{ct("模板")}</span>
          <select
            data-testid="agent-template"
            value={template}
            onChange={(event) => applyTemplate(event.target.value)}
          >
            <option value="">{ct("（空白）")}</option>
            {templates.map((item) => (
              <option key={item.id} value={item.id}>{item.name}</option>
            ))}
          </select>
        </label>
        <label className={styles.field}>
          <span>{ct("名称 *")}</span>
          <input
            data-testid="agent-name"
            required
            maxLength={100}
            autoFocus
            placeholder={ct("例如：发布检查员")}
            value={name}
            onChange={(event) => setName(event.target.value)}
          />
        </label>
      </form>
    </Drawer>
  );
}
