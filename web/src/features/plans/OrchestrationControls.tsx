/** P1-04: explicit, per-thread opt-in automatic dispatch switch and budget. */

import type { ThreadSettings } from "@/lib/api/wire";
import { useChatT } from "@/lib/chatI18n";
import styles from "./OrchestrationControls.module.css";

export function OrchestrationControls({
  settings, readOnly = false, onChange,
}: {
  settings: ThreadSettings;
  readOnly?: boolean;
  onChange: (patch: Partial<ThreadSettings>) => void;
}) {
  const ct = useChatT();
  const mode = typeof settings.orchestrationMode === "string"
    ? settings.orchestrationMode : "off";
  const raw = settings.orchestrationBudget;
  const budget = raw && typeof raw === "object" && !Array.isArray(raw)
    ? raw as Record<string, unknown> : {};
  const maxTasks = typeof budget.maxTasks === "number"
    ? budget.maxTasks : 3;
  return (
    <div className={styles.bar} data-testid="orchestration-controls">
      <span className={styles.label}>{ct("自动派发")}</span>
      <select
        aria-label={ct("自动派发")}
        data-testid="orchestration-mode"
        value={mode}
        disabled={readOnly}
        onChange={(event) => onChange({
          orchestrationMode: event.target.value,
        })}
      >
        <option value="off">{ct("关闭")}</option>
        <option value="ask">{ct("询问")}</option>
        <option value="auto">{ct("自动")}</option>
      </select>
      {mode !== "off" ? (
        <label className={styles.budget}>
          <span>{ct("最多任务")}</span>
          <input
            type="number"
            min={1}
            max={8}
            data-testid="orchestration-max-tasks"
            value={maxTasks}
            disabled={readOnly}
            onChange={(event) => {
              const value = Math.max(
                1, Math.min(8, Number(event.target.value) || 1),
              );
              onChange({
                orchestrationBudget: { ...budget, maxTasks: value },
              });
            }}
          />
        </label>
      ) : null}
      {mode === "ask" ? (
        <span className={styles.hint}>{ct("询问模式只提议，不自动派发")}</span>
      ) : null}
    </div>
  );
}
