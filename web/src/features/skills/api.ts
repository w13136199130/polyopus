/** Skill packs (library) + expert assembly. */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { agents, expertMarket, skillMarket, skills } from "@/lib/api/endpoints";
import type { SkillDisplay } from "@/lib/api/wire";

export const skillKeys = {
  packs: ["skill-packs"] as const,
  catalog: ["skill-catalog"] as const,
  market: ["skill-market"] as const,
  packSkills: (packId: string) => ["pack-skills", packId] as const,
  skill: (packId: string, skillId: string) =>
    ["pack-skill", packId, skillId] as const,
  catalogSkill: (skillId: string) => ["catalog-skill", skillId] as const,
  usage: (skillId: string) => ["skill-usage", skillId] as const,
  agent: (agentId: string) => ["agent-skills", agentId] as const,
};

export function useSkillPacks() {
  return useQuery({ queryKey: skillKeys.packs, queryFn: () => skills.listPacks() });
}

export function useSkillCatalog() {
  return useQuery({ queryKey: skillKeys.catalog, queryFn: () => skills.list() });
}

export function useSkillMarket(
  category = "", query = "", enabled = true,
) {
  return useQuery({
    queryKey: [...skillKeys.market, category, query.trim()],
    queryFn: () => skillMarket.list(category, query),
    enabled,
  });
}

export function useExpertMarket(query = "", scene = "", enabled = true) {
  return useQuery({
    queryKey: ["expert-market", query.trim(), scene],
    queryFn: () => expertMarket.list(query, scene),
    enabled,
  });
}

export function useImportExpertMarket() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (slug: string) => expertMarket.importPack(slug),
    onSuccess: () => invalidateLibrary(client),
  });
}

export function useInstallExpertMarket() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (slug: string) => expertMarket.install(slug),
    onSuccess: () => {
      invalidateLibrary(client);
      void client.invalidateQueries({ queryKey: ["agents"] });
    },
  });
}

export function useUninstallExpertMarket() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (agentId: string) => expertMarket.uninstall(agentId),
    onSuccess: () => {
      invalidateLibrary(client);
      void client.invalidateQueries({ queryKey: ["agents"] });
    },
  });
}

export function useInstallMarketEntry() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (input: { entryId: string; name?: string; agentId?: string }) =>
      skillMarket.install(input.entryId, input.name, input.agentId),
    onSuccess: () => {
      invalidateLibrary(client);
      void client.invalidateQueries({ queryKey: ["agent-skills"] });
    },
  });
}

export function usePackSkills(packId: string | null) {
  return useQuery({
    queryKey: skillKeys.packSkills(packId ?? "none"),
    queryFn: () => skills.listPackSkills(packId as string),
    enabled: packId !== null,
  });
}

export function useSetCatalogSkillEnabled() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (input: { skillId: string; enabled: boolean }) =>
      skills.setEnabled(input.skillId, input.enabled),
    onSuccess: (_data, input) => {
      void client.invalidateQueries({ queryKey: skillKeys.catalog });
      void client.invalidateQueries({
        queryKey: skillKeys.catalogSkill(input.skillId),
      });
      void client.invalidateQueries({ queryKey: ["agent-skills"] });
    },
  });
}

export function useDeletePackSkill() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (input: { packId: string; skillId: string }) =>
      skills.deleteSkill(input.packId, input.skillId),
    onSuccess: (_data, input) => {
      invalidateLibrary(client);
      void client.invalidateQueries({ queryKey: ["pack-skills"] });
      void client.invalidateQueries({ queryKey: ["agent-skills"] });
      void client.invalidateQueries({
        queryKey: skillKeys.catalogSkill(input.skillId),
      });
    },
  });
}

export function useCatalogSkill(skillId: string | null) {
  return useQuery({
    queryKey: skillKeys.catalogSkill(skillId ?? "none"),
    queryFn: () => skills.getById(skillId as string),
    enabled: skillId !== null,
  });
}

export function useSkillUsage(skillId: string | null, enabled = true) {
  return useQuery({
    queryKey: skillKeys.usage(skillId ?? "none"),
    queryFn: () => skills.usage(skillId as string, 20),
    enabled: skillId !== null && enabled,
  });
}

export function usePackSkill(packId: string | null, skillId: string | null) {
  return useQuery({
    queryKey: skillKeys.skill(packId ?? "none", skillId ?? "none"),
    queryFn: () => skills.getSkill(packId as string, skillId as string),
    enabled: packId !== null && skillId !== null,
  });
}

function invalidateLibrary(client: ReturnType<typeof useQueryClient>) {
  void client.invalidateQueries({ queryKey: skillKeys.packs });
  void client.invalidateQueries({ queryKey: skillKeys.catalog });
}

export function useCreatePack() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (body: { name: string; description?: string; shared?: boolean }) =>
      skills.createPack(body),
    onSuccess: () => invalidateLibrary(client),
  });
}

export function useUpdatePack() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (input: {
      packId: string; name?: string; description?: string; shared?: boolean;
    }) => skills.updatePack(input.packId, {
      name: input.name,
      description: input.description,
      shared: input.shared,
    }),
    onSuccess: () => invalidateLibrary(client),
  });
}

export function useDeletePack() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (packId: string) => skills.deletePack(packId),
    onSuccess: () => invalidateLibrary(client),
  });
}

export function useImportPack() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (body: {
      contentBase64: string; filename?: string; name?: string;
    }) => skills.importPack(body),
    onSuccess: () => invalidateLibrary(client),
  });
}

export function useCreateSkill(packId: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (body: {
      name: string; description?: string; emoji?: string; content: string;
      display?: SkillDisplay; metadata?: Record<string, string>;
      version?: string; dependencies?: string[]; allowedTools?: string[];
    }) => skills.createSkill(packId, body),
    onSuccess: () => {
      invalidateLibrary(client);
      void client.invalidateQueries({ queryKey: skillKeys.packSkills(packId) });
    },
  });
}

export function useUpdateSkill(packId: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (input: {
      skillId: string; name?: string; description?: string;
      emoji?: string; content?: string;
      display?: SkillDisplay; metadata?: Record<string, string>;
      version?: string; dependencies?: string[]; allowedTools?: string[];
    }) => skills.updateSkill(packId, input.skillId, {
      name: input.name,
      description: input.description,
      emoji: input.emoji,
      content: input.content,
      display: input.display,
      metadata: input.metadata,
      ...(input.version !== undefined ? { version: input.version } : {}),
      ...(input.dependencies !== undefined
        ? { dependencies: input.dependencies } : {}),
      ...(input.allowedTools !== undefined
        ? { allowedTools: input.allowedTools } : {}),
    }),
    onSuccess: (_data, input) => {
      invalidateLibrary(client);
      void client.invalidateQueries({ queryKey: skillKeys.packSkills(packId) });
      void client.invalidateQueries({
        queryKey: skillKeys.skill(packId, input.skillId),
      });
    },
  });
}

export function useDeleteSkill(packId: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (skillId: string) => skills.deleteSkill(packId, skillId),
    onSuccess: () => {
      invalidateLibrary(client);
      void client.invalidateQueries({ queryKey: skillKeys.packSkills(packId) });
    },
  });
}

export function useAgentSkills(agentId: string | null) {
  return useQuery({
    queryKey: skillKeys.agent(agentId ?? "none"),
    queryFn: () => agents.listSkills(agentId as string),
    enabled: agentId !== null,
  });
}

export function useSetAgentSkills(agentId: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (
      payload: string[] | Array<{ skillId: string; enabled: boolean }>,
    ) => agents.setSkills(agentId, payload),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: skillKeys.agent(agentId) });
    },
  });
}

export function usePolishSkill(packId: string) {
  return useMutation({
    mutationFn: (body: {
      text: string;
      field: "description" | "displayName" | "displayDescription" | "content";
      locale: "zh" | "en";
    }) => skills.polish(packId, body),
  });
}
