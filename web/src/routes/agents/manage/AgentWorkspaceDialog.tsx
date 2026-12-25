/** Expert workspace opened in the same large module dialog as the ⋯ menu. */

import { AgentModuleDialog } from "./AgentModuleDialog";
import { WorkspacePage } from "@/routes/workspace/WorkspacePage";
import type { AgentRow } from "@/lib/api/wire";
import { useExpertT } from "@/lib/expertI18n";

export function AgentWorkspaceDialog({
  agent, onClose,
}: {
  agent: AgentRow | null;
  onClose: () => void;
}) {
  const ct = useExpertT();
  if (!agent) return null;
  return (
    <AgentModuleDialog
      open
      onOpenChange={(next) => { if (!next) onClose(); }}
      title={ct("工作区")}
      flush
    >
      <WorkspacePage
        scope={`agent:${agent.agentId}`}
        label={agent.name}
        onClose={onClose}
        modal
      />
    </AgentModuleDialog>
  );
}
