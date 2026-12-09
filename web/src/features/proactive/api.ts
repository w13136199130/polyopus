/** Proactive care settings, delivery log and manual trigger. */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { proactive } from "@/lib/api/endpoints";
import type { ProactiveSettings } from "@/lib/api/wire";

export const proactiveKeys = {
  settings: (agentId?: string) =>
    ["proactive", "settings", agentId ?? ""] as const,
  events: (agentId?: string) =>
    ["proactive", "events", agentId ?? ""] as const,
};

export function useProactiveSettings(agentId?: string) {
  return useQuery({
    queryKey: proactiveKeys.settings(agentId),
    queryFn: () => proactive.settings(agentId),
  });
}

export function useSetProactiveSettings(agentId?: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (body: Omit<ProactiveSettings, "lastRunAt">) =>
      proactive.setSettings({ ...body, agentId }),
    onSuccess: () => {
      void client.invalidateQueries({
        queryKey: proactiveKeys.settings(agentId),
      });
    },
  });
}

export function useProactiveEvents(agentId?: string) {
  return useQuery({
    queryKey: proactiveKeys.events(agentId),
    queryFn: () => proactive.events(agentId),
  });
}

export function useRunProactive(agentId?: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: () => proactive.run(agentId),
    onSuccess: () => {
      void client.invalidateQueries({
        queryKey: proactiveKeys.events(agentId),
      });
      void client.invalidateQueries({
        queryKey: proactiveKeys.settings(agentId),
      });
      void client.invalidateQueries({ queryKey: ["threads"] });
      void client.invalidateQueries({ queryKey: ["notifications"] });
    },
  });
}
