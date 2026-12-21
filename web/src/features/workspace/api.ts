/** Workspace docs/tree hooks shared by the Dock, workspace page and profile views. */

import { useQuery } from "@tanstack/react-query";
import { workspace } from "@/lib/api/endpoints";
import type { WorkspaceDoc, WorkspaceDocList } from "@/lib/api/wire";

export const workspaceKeys = {
  docs: (scope: string) => ["workspace-docs", scope] as const,
  tree: (scope: string) => ["workspace-tree", scope] as const,
};

export function useWorkspaceDocs(scope = "user", enabled = true) {
  return useQuery({
    queryKey: workspaceKeys.docs(scope),
    queryFn: () => workspace.docs(scope),
    enabled,
  });
}

export function workspaceDoc(
  data: WorkspaceDocList | undefined,
  name: string,
): WorkspaceDoc | undefined {
  return data?.items.find((item) => item.name === name);
}
