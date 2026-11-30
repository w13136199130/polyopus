/** Expert skills: catalog + per-agent CRUD. */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { agents, skills } from "@/lib/api/endpoints";

export const skillKeys = {
  catalog: ["skill-catalog"] as const,
  agent: (agentId: string) => ["agent-skills", agentId] as const,
  one: (agentId: string, slug: string) =>
    ["agent-skill", agentId, slug] as const,
};

export function useSkillCatalog() {
  return useQuery({
    queryKey: skillKeys.catalog,
    queryFn: () => skills.list(),
  });
}

export function useAgentSkills(agentId: string | null) {
  return useQuery({
    queryKey: skillKeys.agent(agentId ?? "none"),
    queryFn: () => agents.listSkills(agentId as string),
    enabled: agentId !== null,
  });
}

export function useAgentSkill(agentId: string | null, slug: string | null) {
  return useQuery({
    queryKey: skillKeys.one(agentId ?? "none", slug ?? "none"),
    queryFn: () => agents.getSkill(agentId as string, slug as string),
    enabled: agentId !== null && slug !== null,
  });
}

function invalidate(
  client: ReturnType<typeof useQueryClient>, agentId: string,
) {
  void client.invalidateQueries({ queryKey: skillKeys.catalog });
  void client.invalidateQueries({ queryKey: skillKeys.agent(agentId) });
}

export function useCreateSkill(agentId: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (input: {
      slug: string; name: string; description?: string; content: string;
    }) => agents.createSkill(agentId, input),
    onSuccess: () => invalidate(client, agentId),
  });
}

export function useUpdateSkill(agentId: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (input: {
      slug: string;
      name?: string;
      description?: string;
      content?: string;
    }) => agents.updateSkill(agentId, input.slug, {
      name: input.name,
      description: input.description,
      content: input.content,
    }),
    onSuccess: (_data, input) => {
      invalidate(client, agentId);
      void client.invalidateQueries({
        queryKey: skillKeys.one(agentId, input.slug),
      });
    },
  });
}

export function useToggleSkill(agentId: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (input: { slug: string; enabled: boolean }) =>
      agents.toggleSkill(agentId, input.slug, input.enabled),
    onSuccess: () => invalidate(client, agentId),
  });
}

export function useDeleteSkill(agentId: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (slug: string) => agents.deleteSkill(agentId, slug),
    onSuccess: () => invalidate(client, agentId),
  });
}
