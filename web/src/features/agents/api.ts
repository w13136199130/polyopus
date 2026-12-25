/** Expert/agent data hooks (V1-11). */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { agents } from "@/lib/api/endpoints";

export const agentKeys = {
  list: ["agents"] as const,
};

export function useAgents(enabled = true) {
  return useQuery({
    queryKey: agentKeys.list,
    queryFn: () => agents.list(),
    refetchInterval: enabled ? 10_000 : false,
    enabled,
  });
}

function useInvalidate() {
  const client = useQueryClient();
  return () => void client.invalidateQueries({ queryKey: agentKeys.list });
}

export function useCreateAgent() {
  const invalidate = useInvalidate();
  return useMutation({ mutationFn: agents.create, onSuccess: invalidate });
}

export function useImportAgentTemplate() {
  const invalidate = useInvalidate();
  return useMutation({
    mutationFn: (input: {
      template: Record<string, unknown>;
      templateId?: string;
      name?: string;
      overwrite?: boolean;
    }) => agents.importTemplate(input),
    onSuccess: invalidate,
  });
}

export function useCreateAgentFromTemplate() {
  const invalidate = useInvalidate();
  return useMutation({
    mutationFn: (input: {
      templateId: string;
      name?: string;
      description?: string;
      model?: string;
    }) => agents.fromTemplate(input),
    onSuccess: invalidate,
  });
}

export function useImportAgentBundle() {
  const invalidate = useInvalidate();
  return useMutation({
    mutationFn: (input: {
      bundle: Parameters<typeof agents.importBundle>[0];
      name?: string;
    }) => agents.importPoly(input.bundle, input.name),
    onSuccess: invalidate,
  });
}

/** Agent-scoped budget/quota settings and live usage (G-EXP-03). */
export function useAgentBudget(agentId: string | null) {
  return useQuery({
    queryKey: ["agent-budget", agentId ?? "none"] as const,
    queryFn: () => agents.budget(agentId as string),
    enabled: agentId !== null,
  });
}

export function useSaveAgentBudget(agentId: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (input: Parameters<typeof agents.setBudget>[1]) =>
      agents.setBudget(agentId, input),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: ["agent-budget", agentId] });
      void client.invalidateQueries({ queryKey: ["admin-quotas"] });
    },
  });
}

export function useUpdateAgent() {
  const invalidate = useInvalidate();
  return useMutation({
    mutationFn: (input: {
      agentId: string;
      body: {
        name?: string; description?: string; model?: string;
        systemPrompt?: string; status?: string;
        avatar?: string; color?: string; tagline?: string; mbti?: string;
        visibility?: "private" | "all";
        knowledge?: string[];
        storageBackendId?: string;
      };
    }) => agents.update(input.agentId, input.body),
    onSuccess: invalidate,
  });
}

export function usePublishAgent() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: agents.publish,
    onSuccess: (_agent, agentId) => {
      void client.invalidateQueries({ queryKey: agentKeys.list });
      void client.invalidateQueries({ queryKey: ["agent-versions", agentId] });
      void client.invalidateQueries({ queryKey: ["agent-version", agentId] });
    },
  });
}

export function useDeleteAgent() {
  const invalidate = useInvalidate();
  return useMutation({ mutationFn: agents.remove, onSuccess: invalidate });
}

export function useTestAgent() {
  return useMutation({
    mutationFn: (input: { agentId: string; message: string }) =>
      agents.test(input.agentId, input.message),
  });
}

/** CAP-04/05: resolved capabilities for the expert (or one thread). */
export function useAgentEffective(
  agentId: string | null, threadId?: string | null,
) {
  return useQuery({
    queryKey: ["agent-effective", agentId ?? "none", threadId ?? "none"],
    queryFn: () => agents.effective(agentId as string, {
      threadId: threadId ?? undefined,
    }),
    enabled: agentId !== null,
    staleTime: 5_000,
  });
}

/** CAP-04/05: explain one capability; disabled until a capability is chosen. */
export function useAgentExplain(
  agentId: string | null,
  capability: string | null,
  item?: string,
  threadId?: string | null,
) {
  return useQuery({
    queryKey: [
      "agent-explain", agentId ?? "none", capability ?? "none",
      item ?? "", threadId ?? "none",
    ],
    queryFn: () => agents.explain(agentId as string, {
      capability: capability as string,
      item,
      threadId: threadId ?? undefined,
    }),
    enabled: agentId !== null && capability !== null,
    staleTime: 5_000,
  });
}

export function useAgentFiles(agentId: string | null) {
  return useQuery({
    queryKey: ["agent-files", agentId ?? "none"],
    queryFn: () => agents.listFiles(agentId as string),
    enabled: agentId !== null,
  });
}

export function useSaveAgentFile(agentId: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (input: { name: string; content: string }) =>
      agents.putFile(agentId, input.name, input.content),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: ["agent-files", agentId] });
      void client.invalidateQueries({ queryKey: agentKeys.list });
      void client.invalidateQueries({ queryKey: ["workspace-tree"] });
    },
  });
}

export function useDeleteAgentFile(agentId: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (name: string) => agents.deleteFile(agentId, name),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: ["agent-files", agentId] });
      void client.invalidateQueries({ queryKey: agentKeys.list });
      void client.invalidateQueries({ queryKey: ["workspace-tree"] });
    },
  });
}

export function useRenameAgentFile(agentId: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (input: { name: string; to: string }) =>
      agents.renameFile(agentId, input.name, input.to),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: ["agent-files", agentId] });
      void client.invalidateQueries({ queryKey: agentKeys.list });
      void client.invalidateQueries({ queryKey: ["workspace-tree"] });
    },
  });
}

export function useAgentVersions(agentId: string | null) {
  return useQuery({
    queryKey: ["agent-versions", agentId ?? "none"],
    queryFn: () => agents.listVersions(agentId as string),
    enabled: agentId !== null,
  });
}

export function useRollbackAgent(agentId: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (version: number) => agents.rollback(agentId, version),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: ["agent-versions", agentId] });
      void client.invalidateQueries({ queryKey: ["agent-files", agentId] });
      void client.invalidateQueries({ queryKey: agentKeys.list });
    },
  });
}

export function useAgentVersion(agentId: string | null, version: number | null) {
  return useQuery({
    queryKey: ["agent-version", agentId ?? "none", version ?? 0],
    queryFn: () => agents.getVersion(agentId as string, version as number),
    enabled: agentId !== null && version !== null,
  });
}
