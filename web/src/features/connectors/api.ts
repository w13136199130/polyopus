/** Connector catalog/instances hooks (V1-14). */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { connectors } from "@/lib/api/endpoints";

export const connectorKeys = {
  catalog: ["connector-catalog"] as const,
  instances: ["connector-instances"] as const,
  tools: (instanceId: string) => ["connector-tools", instanceId] as const,
};

export function useConnectorCatalog() {
  return useQuery({ queryKey: connectorKeys.catalog, queryFn: connectors.catalog });
}

export function useConnectorInstances() {
  return useQuery({
    queryKey: connectorKeys.instances,
    queryFn: connectors.instances,
    refetchInterval: 10_000,
  });
}

function useInvalidate() {
  const client = useQueryClient();
  return () => void client.invalidateQueries({ queryKey: connectorKeys.instances });
}

export function useCreateConnector() {
  const invalidate = useInvalidate();
  return useMutation({ mutationFn: connectors.create, onSuccess: invalidate });
}

export function useUpdateConnector() {
  const invalidate = useInvalidate();
  return useMutation({
    mutationFn: ({ instanceId, ...body }: {
      instanceId: string;
      displayName?: string;
      config?: Record<string, unknown>;
      shared?: boolean;
      defaultOpen?: boolean;
      status?: string;
    }) => connectors.update(instanceId, body),
    onSuccess: invalidate,
  });
}

export function useConnectorTools(instanceId: string | null) {
  return useQuery({
    queryKey: connectorKeys.tools(instanceId ?? ""),
    queryFn: () => connectors.tools(instanceId as string),
    enabled: Boolean(instanceId),
  });
}

export function useUpdateConnectorTool() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: ({ instanceId, toolKey, enabled }: {
      instanceId: string;
      toolKey: string;
      enabled: boolean;
    }) => connectors.toggleTool(instanceId, { toolKey, enabled }),
    onSuccess: (_result, variables) => {
      void client.invalidateQueries({
        queryKey: connectorKeys.tools(variables.instanceId),
      });
      void client.invalidateQueries({ queryKey: connectorKeys.instances });
    },
  });
}

export function useDiscoverConnector() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: connectors.discover,
    onSuccess: (_result, instanceId) => {
      void client.invalidateQueries({ queryKey: connectorKeys.tools(instanceId) });
      void client.invalidateQueries({ queryKey: connectorKeys.instances });
    },
  });
}

export function useProbeConnector() {
  const invalidate = useInvalidate();
  return useMutation({ mutationFn: connectors.probe, onSuccess: invalidate });
}

export function useDeleteConnector() {
  const invalidate = useInvalidate();
  return useMutation({ mutationFn: connectors.remove, onSuccess: invalidate });
}

export function useImportOpenApi() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: connectors.importOpenApi,
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: connectorKeys.instances });
      void client.invalidateQueries({ queryKey: connectorKeys.catalog });
      void client.invalidateQueries({ queryKey: ["tools"] });
    },
  });
}

export function useStartOAuth() {
  return useMutation({ mutationFn: connectors.oauthStart });
}

export function useOAuthPending(stateId: string | null) {
  return useQuery({
    queryKey: ["connector-oauth-pending", stateId ?? ""],
    queryFn: () => connectors.oauthPending(stateId as string),
    enabled: Boolean(stateId),
    refetchInterval: (query) => (
      query.state.data?.status === "pending" ? 2_000 : false
    ),
  });
}

export function useRefreshConnectorOAuth() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: connectors.oauthRefresh,
    onSuccess: (_data, instanceId) => {
      void client.invalidateQueries({ queryKey: connectorKeys.instances });
      void client.invalidateQueries({ queryKey: connectorKeys.tools(instanceId) });
    },
  });
}

export function useRevokeConnectorOAuth() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: connectors.oauthRevoke,
    onSuccess: (_data, instanceId) => {
      void client.invalidateQueries({ queryKey: connectorKeys.instances });
      void client.invalidateQueries({ queryKey: connectorKeys.tools(instanceId) });
    },
  });
}
