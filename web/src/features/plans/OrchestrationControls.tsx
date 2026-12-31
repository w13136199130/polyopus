/** P1-04: automatic orchestration is the default.
 *
 * Act conversations route complex work to subagents without a per-thread
 * mode selector. Only legacy ask-mode decisions still need a confirmation
 * prompt, so this component renders nothing for the normal automatic flow.
 */

import { useState } from "react";
import { apiErrorMessage } from "@/lib/api/client";
import type { ThreadSettings } from "@/lib/api/wire";
import { useChatT } from "@/lib/chatI18n";
import {
  useConfirmOrchestration,
  useDismissOrchestration,
  useOrchestrationDecisions,
} from "./orchestration";
import styles from "./OrchestrationControls.module.css";

export function OrchestrationControls({
  settings, mode, readOnly = false, threadId = null,
}: {
  settings: ThreadSettings;
  mode: "act" | "ask" | "plan";
  readOnly?: boolean;
  threadId?: string | null;
}) {
  const ct = useChatT();
  const [error, setError] = useState("");
  const dispatchMode = typeof settings.orchestrationMode === "string"
    ? settings.orchestrationMode : "auto";
  const isAct = mode === "act";
  const askEnabled = isAct && !readOnly && dispatchMode === "ask"
    && Boolean(threadId);
  const decisions = useOrchestrationDecisions(threadId, askEnabled);
  const confirm = useConfirmOrchestration();
  const dismiss = useDismissOrchestration();
  // Only the newest decision may prompt. Resolving it (or any later turn)
  // must not resurrect an older pending proposal.
  const latest = decisions.data?.items[0];
  const pending = askEnabled && latest?.decision === "needs_confirmation"
    ? latest : undefined;
  const previewTasks = pending?.detail.previewTasks;
  const taskCount = Array.isArray(previewTasks)
    ? previewTasks.length : pending?.candidates.length ?? 0;
  const busy = confirm.isPending || dismiss.isPending;

  const resolve = async (action: "confirm" | "dismiss") => {
    if (!pending || !threadId) return;
    setError("");
    try {
      if (action === "confirm") {
        await confirm.mutateAsync({
          threadId, decisionId: pending.decisionId,
        });
      } else {
        await dismiss.mutateAsync({
          threadId, decisionId: pending.decisionId,
        });
      }
    } catch (reason) {
      setError(apiErrorMessage(reason));
    }
  };

  if (!pending && !error) return null;

  return (
    <div className={styles.wrap} data-testid="orchestration-controls">
      {pending ? (
        <div className={styles.prompt} data-testid="orchestration-confirm">
          <span>
            {ct("已识别到可拆分的任务，是否派发 {n} 个并行任务？", {
              n: taskCount,
            })}
          </span>
          <div className={styles.promptActions}>
            <button
              type="button"
              data-testid="orchestration-confirm-yes"
              disabled={busy}
              onClick={() => void resolve("confirm")}
            >
              {ct("派发")}
            </button>
            <button
              type="button"
              data-testid="orchestration-confirm-no"
              disabled={busy}
              onClick={() => void resolve("dismiss")}
            >
              {ct("不派发")}
            </button>
          </div>
        </div>
      ) : null}
      {error ? (
        <p className={styles.error} role="alert" data-testid="orchestration-error">
          {error}
        </p>
      ) : null}
    </div>
  );
}
