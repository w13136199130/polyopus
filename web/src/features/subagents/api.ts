/** Per-expert subagent definitions + built-in catalog. */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { agents, subagentCatalog } from "@/lib/api/endpoints";

export const subagentKeys = {
  list: (agentId: string | null) => ["subagents", agentId ?? ""] as const,
  catalog: ["subagent-catalog"] as const,
};

export function useSubagents(agentId: string | null) {
  return useQuery({
    queryKey: subagentKeys.list(agentId),
    queryFn: () => agents.subagents(agentId as string),
    enabled: Boolean(agentId),
  });
}

export function useSubagentCatalog(query = "", category = "") {
  return useQuery({
    queryKey: [...subagentKeys.catalog, query, category],
    queryFn: () => subagentCatalog.list(query, category),
    staleTime: 5 * 60_000,
  });
}

function useInvalidate(agentId: string) {
  const client = useQueryClient();
  return () => void client.invalidateQueries({
    queryKey: subagentKeys.list(agentId),
  });
}

export function useCreateSubagent(agentId: string) {
  const invalidate = useInvalidate(agentId);
  return useMutation({
    mutationFn: (body: {
      slug: string; name: string; description: string; instructions: string;
      emoji?: string; color?: string; model?: string | null;
    }) => agents.createSubagent(agentId, body),
    onSuccess: invalidate,
  });
}

export function useUpdateSubagent(agentId: string) {
  const invalidate = useInvalidate(agentId);
  return useMutation({
    mutationFn: (input: {
      subagentId: string;
      body: {
        name?: string; description?: string; instructions?: string;
        emoji?: string; color?: string; model?: string | null;
      };
    }) => agents.updateSubagent(agentId, input.subagentId, input.body),
    onSuccess: invalidate,
  });
}

export function useDeleteSubagent(agentId: string) {
  const invalidate = useInvalidate(agentId);
  return useMutation({
    mutationFn: (subagentId: string) =>
      agents.removeSubagent(agentId, subagentId),
    onSuccess: invalidate,
  });
}

export function useInstallSubagent(agentId: string) {
  const invalidate = useInvalidate(agentId);
  return useMutation({
    mutationFn: (catalogId: string) =>
      agents.installSubagent(agentId, catalogId),
    onSuccess: invalidate,
  });
}

export function useUpgradeSubagent(agentId: string) {
  const invalidate = useInvalidate(agentId);
  return useMutation({
    mutationFn: (subagentId: string) =>
      agents.upgradeSubagent(agentId, subagentId),
    onSuccess: invalidate,
  });
}
