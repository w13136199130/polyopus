/** Feishu channel hooks (v1.1). */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { agents, channels } from "@/lib/api/endpoints";

export const channelKeys = {
  list: ["channels"] as const,
  agent: (agentId: string) => ["agent-channels", agentId] as const,
};

export function useChannels() {
  return useQuery({ queryKey: channelKeys.list, queryFn: channels.list });
}

function useInvalidate() {
  const client = useQueryClient();
  return () => void client.invalidateQueries({ queryKey: channelKeys.list });
}

export function useCreateChannel() {
  const invalidate = useInvalidate();
  return useMutation({ mutationFn: channels.create, onSuccess: invalidate });
}

export function useUpdateChannel() {
  const invalidate = useInvalidate();
  return useMutation({
    mutationFn: ({ channelId, ...body }: {
      channelId: string;
      displayName?: string;
      appId?: string;
      appSecret?: string;
      verificationToken?: string;
      encryptKey?: string;
      approvers?: string[];
      status?: string;
    }) => channels.update(channelId, body),
    onSuccess: invalidate,
  });
}

export function useAgentChannels(agentId: string | null) {
  return useQuery({
    queryKey: channelKeys.agent(agentId ?? ""),
    queryFn: () => agents.channels(agentId as string),
    enabled: Boolean(agentId),
  });
}

export function useSetAgentChannels(agentId: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (channelIds: string[]) => agents.setChannels(agentId, channelIds),
    onSuccess: () => {
      // A channel is single-owner: binding it for this expert also changes the
      // other experts' channel-switch state.
      void client.invalidateQueries({ queryKey: ["agent-channels"] });
      void client.invalidateQueries({ queryKey: channelKeys.list });
    },
  });
}

export function useProbeChannel() {
  const invalidate = useInvalidate();
  return useMutation({ mutationFn: channels.probe, onSuccess: invalidate });
}

export function useDeleteChannel() {
  const invalidate = useInvalidate();
  return useMutation({ mutationFn: channels.remove, onSuccess: invalidate });
}
