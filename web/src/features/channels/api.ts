/** Feishu channel hooks (v1.1). */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { agents, channels } from "@/lib/api/endpoints";
import type { ChannelRouteInput } from "@/lib/api/wire";

export const channelKeys = {
  list: ["channels"] as const,
  agent: (agentId: string) => ["agent-channels", agentId] as const,
  routes: (channelId: string) => ["channel-routes", channelId] as const,
};

export function useChannels(enabled = true) {
  return useQuery({
    queryKey: channelKeys.list,
    queryFn: channels.list,
    enabled,
  });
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

export function useAgentChannels(agentId: string | null, enabled = true) {
  return useQuery({
    queryKey: channelKeys.agent(agentId ?? ""),
    queryFn: () => agents.channels(agentId as string),
    enabled: Boolean(agentId) && enabled,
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

export function useChannelRoutes(channelId: string | null) {
  return useQuery({
    queryKey: channelKeys.routes(channelId ?? ""),
    queryFn: () => channels.routes(channelId as string),
    enabled: Boolean(channelId),
  });
}

export function useSetChannelRoutes(channelId: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (items: ChannelRouteInput[]) =>
      channels.setRoutes(channelId, items),
    onSuccess: () => {
      void client.invalidateQueries({
        queryKey: channelKeys.routes(channelId),
      });
      void client.invalidateQueries({ queryKey: channelKeys.list });
    },
  });
}

export function useTestChannelRoute(channelId: string) {
  return useMutation({
    mutationFn: (body: {
      text: string; actor?: string; threadKey?: string; mentions?: string[];
    }) => channels.testRoute(channelId, body),
  });
}
