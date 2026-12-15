/** Resource sharing hooks: user/group principals and visibility modes. */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { groups, resourceGrants } from "@/lib/api/endpoints";

export const grantKeys = {
  options: ["group-options"] as const,
  principals: ["resource-principals"] as const,
  resource: (resourceType: string, resourceKey: string) =>
    ["resource-grants", resourceType, resourceKey] as const,
  access: (resourceType: string, resourceKey: string) =>
    ["resource-grants", resourceType, resourceKey, "access"] as const,
  groupSummary: ["group-access-summary"] as const,
};

export function useGroupOptions(enabled = true) {
  return useQuery({
    queryKey: grantKeys.options,
    queryFn: groups.options,
    enabled,
  });
}

export function usePrincipals(enabled = true) {
  return useQuery({
    queryKey: grantKeys.principals,
    queryFn: resourceGrants.principals,
    enabled,
  });
}

export function useResourceGrants(
  resourceType: string,
  resourceKey: string | null,
  enabled = true,
) {
  return useQuery({
    queryKey: grantKeys.resource(resourceType, resourceKey ?? ""),
    queryFn: () => resourceGrants.list(resourceType, resourceKey as string),
    enabled: Boolean(resourceKey) && enabled,
  });
}

export function useSetResourceGrants() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (input: {
      resourceType: string;
      resourceKey: string;
      groupIds: string[];
      userIds: string[];
      visibility?: "owner" | "groups" | "all";
      expiresAt?: number | null;
    }) => resourceGrants.set(
      input.resourceType, input.resourceKey,
      input.groupIds, input.userIds, input.visibility, input.expiresAt,
    ),
    onSuccess: (_data, input) => {
      void client.invalidateQueries({
        queryKey: grantKeys.resource(input.resourceType, input.resourceKey),
      });
      void client.invalidateQueries({
        queryKey: grantKeys.access(input.resourceType, input.resourceKey),
      });
      void client.invalidateQueries({ queryKey: grantKeys.groupSummary });
    },
  });
}

export function useGrantAccessDiagnostics(
  resourceType: string,
  resourceKey: string | null,
  enabled = true,
) {
  return useQuery({
    queryKey: grantKeys.access(resourceType, resourceKey ?? ""),
    queryFn: () => resourceGrants.access(resourceType, resourceKey as string),
    enabled: Boolean(resourceKey) && enabled,
  });
}

export function useGroupAccessSummary(enabled = true) {
  return useQuery({
    queryKey: grantKeys.groupSummary,
    queryFn: groups.accessSummary,
    enabled,
  });
}

export function useRevokeGrants() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (grantIds: string[]) => resourceGrants.revoke(grantIds),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: ["resource-grants"] });
      void client.invalidateQueries({ queryKey: grantKeys.groupSummary });
      void client.invalidateQueries({ queryKey: ["admin-groups"] });
    },
  });
}
