/** Resource sharing hooks: user/group principals and visibility modes. */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { groups, resourceGrants } from "@/lib/api/endpoints";

export const grantKeys = {
  options: ["group-options"] as const,
  principals: ["resource-principals"] as const,
  resource: (resourceType: string, resourceKey: string) =>
    ["resource-grants", resourceType, resourceKey] as const,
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
    }) => resourceGrants.set(
      input.resourceType, input.resourceKey,
      input.groupIds, input.userIds, input.visibility,
    ),
    onSuccess: (_data, input) => {
      void client.invalidateQueries({
        queryKey: grantKeys.resource(input.resourceType, input.resourceKey),
      });
    },
  });
}
