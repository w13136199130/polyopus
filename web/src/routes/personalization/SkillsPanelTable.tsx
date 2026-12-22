import { Button, StatusTag, Table, type Column } from "@/components/ui";
import type { Skill } from "@/lib/api/wire";
import { SkillIcon } from "@/features/skills/SkillIcon";
import {
  skillDisplayDescription, skillDisplayName,
} from "@/features/skills/display";
import styles from "./PersonalizationPage.module.css";

export function SkillsTable({
  items, builtin, draftBindingsMode, draftBindingSet,
  onToggleDraft, onView, onToggle, onUninstall,
}: {
  items: Skill[];
  builtin: boolean;
  draftBindingsMode: boolean;
  draftBindingSet: Set<string>;
  onToggleDraft: (skillId: string, checked: boolean) => void;
  onView: (skill: Skill) => void;
  onToggle: (skillId: string, enabled: boolean, builtin: boolean, name?: string) => void;
  onUninstall: (skill: Skill) => void;
}) {
  const columns: Array<Column<Skill>> = [
    {
      key: "name",
      header: "名称",
      render: (skill) => (
        <div className={styles.tableSkill}>
          <SkillIcon name={skillDisplayName(skill)} emoji={skill.emoji} size={24} />
          <b>{skillDisplayName(skill)}</b>
        </div>
      ),
    },
    {
      key: "source",
      header: "来源",
      width: "150px",
      render: (skill) => (builtin ? "内置" : skill.packName || "技能包"),
    },
    {
      key: "description",
      header: "描述",
      render: (skill) => skillDisplayDescription(skill) || "暂无描述",
    },
  ];
  if (draftBindingsMode && !builtin) {
    columns.unshift({
      key: "select",
      header: "",
      width: "42px",
      render: (skill) => (
        <input
          type="checkbox"
          data-testid="agent-skill-check"
          aria-label={skillDisplayName(skill)}
          checked={draftBindingSet.has(skill.skillId)}
          onChange={(event) => onToggleDraft(skill.skillId, event.target.checked)}
        />
      ),
    });
  }
  columns.push({
    key: "status",
    header: "状态",
    width: "90px",
    render: (skill) => (
      <StatusTag tone={skill.enabled === false ? "neutral" : "green"}>
        {skill.enabled === false ? "已停用" : "已启用"}
      </StatusTag>
    ),
  });
  columns.push({
    key: "actions",
    header: "",
    width: builtin ? "170px" : "240px",
    render: (skill) => (
      <div className={styles.tableActions}>
        <Button
          size="sm"
          variant="ghost"
          onClick={() => {
            onView(skill);
          }}
        >
          查看详情
        </Button>
        <Button
          size="sm"
          variant={skill.enabled === false ? "primary" : "outline"}
          data-testid={`${builtin ? "builtin" : "installed"}-table-toggle-${skill.skillId}`}
          onClick={() => onToggle(skill.skillId, skill.enabled === false, builtin, skill.name)}
        >
          {skill.enabled === false ? "启用" : "停用"}
        </Button>
        {builtin ? null : (
          <Button
            size="sm"
            variant="outlineDanger"
            data-testid={`installed-table-delete-${skill.skillId}`}
            onClick={() => onUninstall(skill)}
          >
            卸载
          </Button>
        )}
      </div>
    ),
  });
  return (
    <div
      className={styles.skillTable}
      data-testid={builtin ? "builtin-skill-table" : "installed-skill-table"}
    >
      <Table
        caption={builtin ? "内置技能" : "已安装技能"}
        columns={columns}
        rows={items}
        rowKey={(skill) => skill.skillId}
      />
    </div>
  );
}
