/** Expert workspace opened in the same large module dialog as the ⋯ menu. */

import { AgentModuleDialog } from "./AgentModuleDialog";
import { WorkspacePage } from "@/routes/workspace/WorkspacePage";
import type { AgentRow } from "@/lib/api/wire";

export function AgentWorkspaceDialog({
  agent, onClose,
}: {
  agent: AgentRow | null;
  onClose: () => void;
}) {
  if (!agent) return null;
  return (
    <AgentModuleDialog
      open
      onOpenChange={(next) => { if (!next) onClose(); }}
      title="工作区"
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
